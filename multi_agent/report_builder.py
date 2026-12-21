"""
multi_agent/report_builder.py
------------------------------
Report Builder

Called by the Admin Agent when the editor/reviewer loop completes.
Produces a clean, structured HTML email report covering:
  - Activity processed
  - Template used
  - Per-iteration summary
  - Final verdict
  - Remaining critical issues (with specifics)
  - Timeline
"""

from __future__ import annotations

from datetime import datetime
from multi_agent.schemas import MultiAgentJob, ReviewVerdict


def build_report(job: MultiAgentJob) -> str:
    """
    Build a full HTML report for the completed multi-agent job.
    Returns HTML string ready to embed in an email body.
    """
    act = job.activity
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    duration = f"{job.duration_seconds:.0f}s" if job.duration_seconds else "—"

    verdict_colour = {
        ReviewVerdict.PASS_:          "#00aa55",
        ReviewVerdict.NEEDS_REVISION: "#ff6600",
        ReviewVerdict.MAX_ITERATIONS: "#cc0000",
        None:                         "#888888",
    }.get(job.final_verdict, "#888888")

    verdict_label = {
        ReviewVerdict.PASS_:          "✅ PASS — No critical issues remaining",
        ReviewVerdict.NEEDS_REVISION: "⚠️  INCOMPLETE — Critical issues remain",
        ReviewVerdict.MAX_ITERATIONS: "🔴 MAX ITERATIONS REACHED — Manual review required",
        None:                         "Unknown",
    }.get(job.final_verdict, "Unknown")

    # --- Iteration rows ---
    iteration_rows = ""
    for rec in job.iterations:
        row_colour = "#1a2a1a" if rec.verdict == ReviewVerdict.PASS_ else "#2a1a0a"
        iteration_rows += f"""
        <tr style="background:{row_colour}">
          <td style="padding:8px 12px;border-bottom:1px solid #2a2a2a">{rec.iteration}</td>
          <td style="padding:8px 12px;border-bottom:1px solid #2a2a2a;color:#ff6600">{rec.critical_issues_count}</td>
          <td style="padding:8px 12px;border-bottom:1px solid #2a2a2a;color:#ffaa00">{rec.major_issues_count}</td>
          <td style="padding:8px 12px;border-bottom:1px solid #2a2a2a;color:#00cc66">{rec.auto_fixed_count}</td>
          <td style="padding:8px 12px;border-bottom:1px solid #2a2a2a">{rec.verdict.value}</td>
        </tr>"""

    # --- Critical issues detail (from last iteration) ---
    remaining_critical_html = ""
    if job.iterations:
        last_iter = job.iterations[-1]
        if last_iter.critical_issue_details:
            issue_blocks = ""
            for iss in last_iter.critical_issue_details:
                ln = f"Line {iss.get('line_number')}" if iss.get("line_number") else "No specific line"
                code_block = (
                    f'<div style="background:#0a0a0a;padding:6px 10px;margin-top:6px;'
                    f'font-family:monospace;font-size:11px;color:#e8e8e8;border-left:3px solid #ff3333">'
                    f'{_esc(str(iss.get("original_code", ""))[:200])}</div>'
                ) if iss.get("original_code") else ""
                fix_block = (
                    f'<div style="background:#0a1a0a;padding:6px 10px;margin-top:4px;'
                    f'font-family:monospace;font-size:11px;color:#00cc66;border-left:3px solid #00cc66">'
                    f'Suggested: {_esc(str(iss.get("suggested_fix", ""))[:200])}</div>'
                ) if iss.get("suggested_fix") else ""

                issue_blocks += f"""
                <div style="margin-bottom:16px;padding:12px;background:#1a1a1a;border:1px solid #2a2a2a">
                  <div style="color:#ff3333;font-weight:bold;margin-bottom:4px">
                    [{_esc(iss.get('issue_id','?'))}] — {_esc(iss.get('category',''))}
                  </div>
                  <div style="color:#888;font-size:11px;margin-bottom:6px">{ln}</div>
                  <div style="color:#e8e8e8">{_esc(iss.get('description',''))}</div>
                  {code_block}
                  {fix_block}
                </div>"""

            remaining_critical_html = f"""
            <div style="margin-top:24px">
              <div style="color:#ff6600;font-size:13px;letter-spacing:1px;margin-bottom:12px">
                REMAINING CRITICAL ISSUES — ACTION REQUIRED
              </div>
              {issue_blocks}
            </div>"""

    # --- Editor actions summary ---
    editor_actions_html = ""
    all_actions: list[str] = []
    for rec in job.iterations:
        all_actions.extend(rec.editor_actions_taken)
    if all_actions:
        action_items = "".join(f"<li style='margin-bottom:4px'>{_esc(a)}</li>" for a in all_actions)
        editor_actions_html = f"""
        <div style="margin-top:20px">
          <div style="color:#ffaa00;font-size:12px;margin-bottom:8px">EDITOR ACTIONS TAKEN</div>
          <ul style="color:#e8e8e8;font-size:12px;padding-left:20px">{action_items}</ul>
        </div>"""

    html = f"""<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"></head>
<body style="background:#0a0a0a;color:#e8e8e8;font-family:'Courier New',monospace;
             font-size:12px;padding:24px;max-width:900px;margin:0 auto">

  <!-- Header -->
  <div style="background:#1a1a1a;border-bottom:2px solid #ff6600;padding:16px 20px;margin-bottom:24px">
    <div style="color:#ff6600;font-size:16px;font-weight:bold;letter-spacing:2px">
      GRADUATION PROGRAMME
    </div>
    <div style="color:#ffaa00;font-size:12px;letter-spacing:1px;margin-top:4px">
      AUTONOMOUS DQR AGENT — COMPLETION REPORT
    </div>
    <div style="color:#555;font-size:11px;margin-top:8px">{now}</div>
  </div>

  <!-- Activity metadata -->
  <div style="background:#111;padding:16px 20px;margin-bottom:16px;border:1px solid #2a2a2a">
    <div style="color:#ffaa00;font-size:11px;letter-spacing:1px;margin-bottom:10px">ACTIVITY</div>
    <table style="width:100%;font-size:12px">
      <tr>
        <td style="color:#555;padding:3px 0;width:160px">Activity</td>
        <td style="color:#e8e8e8">{_esc(act.activity_name if act else '—')}</td>
      </tr>
      <tr>
        <td style="color:#555;padding:3px 0">Country</td>
        <td style="color:#e8e8e8">{_esc(act.country if act else '—')}</td>
      </tr>
      <tr>
        <td style="color:#555;padding:3px 0">Cycle</td>
        <td style="color:#e8e8e8">{_esc(act.cycle_full if act else '—')}</td>
      </tr>
      <tr>
        <td style="color:#555;padding:3px 0">Template used</td>
        <td style="color:#e8e8e8">{_esc(act.template_name if act else '—')}</td>
      </tr>
      <tr>
        <td style="color:#555;padding:3px 0">Raw data folder</td>
        <td style="color:#e8e8e8;font-size:10px">{_esc(act.raw_folder_path if act else '—')}</td>
      </tr>
      <tr>
        <td style="color:#555;padding:3px 0">Final .do file</td>
        <td style="color:#e8e8e8;font-size:10px">{_esc(job.final_do_file_path or '—')}</td>
      </tr>
      <tr>
        <td style="color:#555;padding:3px 0">Duration</td>
        <td style="color:#e8e8e8">{duration}</td>
      </tr>
    </table>
  </div>

  <!-- Final verdict -->
  <div style="background:#111;padding:16px 20px;margin-bottom:16px;
              border:1px solid {verdict_colour};border-left:4px solid {verdict_colour}">
    <div style="color:#ffaa00;font-size:11px;letter-spacing:1px;margin-bottom:8px">FINAL VERDICT</div>
    <div style="color:{verdict_colour};font-size:14px;font-weight:bold">{verdict_label}</div>
    <div style="color:#555;margin-top:6px">
      {job.total_iterations} iteration{'s' if job.total_iterations != 1 else ''} completed
    </div>
  </div>

  <!-- Iterations table -->
  <div style="background:#111;padding:16px 20px;margin-bottom:16px;border:1px solid #2a2a2a">
    <div style="color:#ffaa00;font-size:11px;letter-spacing:1px;margin-bottom:10px">
      ITERATION SUMMARY
    </div>
    <table style="width:100%;border-collapse:collapse;font-size:12px">
      <thead>
        <tr style="background:#1a1a1a">
          <th style="text-align:left;padding:8px 12px;color:#ffaa00;font-weight:normal">
            ITERATION
          </th>
          <th style="text-align:left;padding:8px 12px;color:#ffaa00;font-weight:normal">
            CRITICAL
          </th>
          <th style="text-align:left;padding:8px 12px;color:#ffaa00;font-weight:normal">
            MAJOR
          </th>
          <th style="text-align:left;padding:8px 12px;color:#ffaa00;font-weight:normal">
            AUTO-FIXED
          </th>
          <th style="text-align:left;padding:8px 12px;color:#ffaa00;font-weight:normal">
            VERDICT
          </th>
        </tr>
      </thead>
      <tbody>{iteration_rows}</tbody>
    </table>
  </div>

  {remaining_critical_html}
  {editor_actions_html}

  <!-- Footer -->
  <div style="margin-top:32px;padding-top:16px;border-top:1px solid #2a2a2a;
              color:#555;font-size:10px;text-align:center">
    Generated by Autonomous DQR Agent · Job ID: {job.job_id}
  </div>

</body>
</html>"""

    return html


def build_plain_text_report(job: MultiAgentJob) -> str:
    """Plain text fallback for email clients that don't render HTML."""
    act = job.activity
    lines = [
        "=" * 60,
        "DQR AGENT COMPLETION REPORT",
        "=" * 60,
        f"Activity  : {act.activity_name if act else '—'}",
        f"Country   : {act.country if act else '—'}",
        f"Cycle     : {act.cycle_full if act else '—'}",
        f"Template  : {act.template_name if act else '—'}",
        f"Iterations: {job.total_iterations}",
        f"Verdict   : {job.final_verdict.value if job.final_verdict else '—'}",
        f"Duration  : {job.duration_seconds:.0f}s" if job.duration_seconds else "Duration  : —",
        "",
    ]
    for rec in job.iterations:
        lines.append(
            f"Iteration {rec.iteration}: critical={rec.critical_issues_count} "
            f"major={rec.major_issues_count} auto-fixed={rec.auto_fixed_count} "
            f"verdict={rec.verdict.value}"
        )

    if job.iterations and job.iterations[-1].critical_issue_details:
        lines += ["", "REMAINING CRITICAL ISSUES:", "-" * 40]
        for iss in job.iterations[-1].critical_issue_details:
            lines.append(f"[{iss.get('issue_id')}] {iss.get('description', '')}")

    lines += ["", "=" * 60]
    return "\n".join(lines)


def _esc(s: str) -> str:
    """HTML escape."""
    return (s.replace("&", "&amp;")
             .replace("<", "&lt;")
             .replace(">", "&gt;")
             .replace('"', "&quot;"))
