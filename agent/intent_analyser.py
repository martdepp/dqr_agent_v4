"""
agent/intent_analyser.py
------------------------
Component 2: Intent Analyser

Reads the full .do file content plus its DoFileMetadata and asks Claude
to determine:
  - What activity/pipeline stage this file covers
  - What data it reads and what it produces
  - What operations it performs
  - What a correct implementation of this intent should look like

The IntentAnalysis is passed to the DQR Review Engine so it can review
the file *against its own purpose*, not against a generic checklist.
"""

from __future__ import annotations

import json

from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage

from config import get_logger, settings, get_model
from tools.schemas import DoFileMetadata, IntentAnalysis
from rag.knowledge_base import get_knowledge_base

logger = get_logger(__name__)

INTENT_SYSTEM_PROMPT = """You are a senior data analyst and Stata programmer with deep expertise in:
- a multi-country poverty graduation programme
- KoBoToolbox survey data pipelines
- Stata DQR (Data Quality Review) workflows
- Consumption aggregate construction (food, recurring, infrequent expenditure)
- Household survey indicators: PPI, HDDS, FIES, asset index, CES-D depression screening

Your task is to read a Stata .do file and its context, then produce a structured analysis
of what this file intends to do, what data it reads and writes, and what a correct
implementation should contain.

You must respond ONLY with a valid JSON object matching this exact structure:
{
  "pipeline_stage": "string — which stage of the programme pipeline this covers",
  "activity_description": "string — 2-3 sentence plain English description of what this file does",
  "data_inputs": ["list of dataset paths/names this file reads"],
  "data_outputs": ["list of dataset paths/names this file saves"],
  "key_operations": ["list of major operations: dedup, reshape, merge, winsorise, score, etc."],
  "expected_dqr_checks": ["list of checks a correct DQR file for this activity must perform"],
  "survey_sections": ["list of survey modules/sections processed, e.g. savings, assets, food_beverage"],
  "analyst_notes": "string or null — anything unusual about this file's structure or scope"
}

Do not include any text outside the JSON object.
"""


def analyse_intent(
    do_file_content: str,
    metadata: DoFileMetadata,
) -> IntentAnalysis:
    """
    Use Claude to analyse the intent of a .do file.

    Parameters
    ----------
    do_file_content : str
        Full text of the .do file.
    metadata : DoFileMetadata
        Pre-parsed metadata from the filename and folder path.

    Returns
    -------
    IntentAnalysis
        Structured intent object used by the DQR review engine.
    """
    kb = get_knowledge_base()

    # Retrieve relevant programme knowledge to give the LLM context
    rag_context = kb.query(
        f"{metadata.activity} {metadata.pipeline_stage} {metadata.programme} DQR intent",
        k=4,
    )
    rag_text = "\n\n".join(
        f"[Knowledge: {chunk['metadata'].get('category', 'general')}]\n{chunk['content']}"
        for chunk in rag_context
    )

    user_message = f"""
## File Metadata
- Path: {metadata.raw_path}
- Cycle: {metadata.cycle_full}
- Programme: {metadata.programme}
- Activity: {metadata.activity}
- File type: {metadata.file_type}
- Country: {metadata.country}
- Pipeline stage (inferred from path): {metadata.pipeline_stage}

## Relevant Programme Knowledge
{rag_text}

## Full .do File Content
```stata
{do_file_content}
```

Analyse this file's intent and respond with the JSON structure specified.
"""

    llm = ChatOpenAI(
        model=get_model(settings),
        openai_api_key=settings.openai_api_key,
        base_url=settings.openai_api_base or None,
        temperature=0,
        max_tokens=2048,
    )

    logger.info("Analysing intent for: %s", metadata.filename)
    response = llm.invoke([
        SystemMessage(content=INTENT_SYSTEM_PROMPT),
        HumanMessage(content=user_message),
    ])

    raw = response.content.strip()

    # Strip markdown code fences if present
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.strip()

    try:
        data = json.loads(raw)
        intent = IntentAnalysis(**data)
        logger.info(
            "Intent analysed | stage=%s | sections=%s",
            intent.pipeline_stage,
            intent.survey_sections,
        )
        return intent
    except Exception as exc:
        logger.error("Failed to parse intent response: %s\nRaw: %s", exc, raw[:500])
        # Return a minimal intent so the pipeline can continue
        return IntentAnalysis(
            pipeline_stage=metadata.pipeline_stage or "Unknown",
            activity_description=f"Could not fully parse intent: {exc}",
            analyst_notes=f"Intent analysis parsing failed. Raw LLM output: {raw[:200]}",
        )
