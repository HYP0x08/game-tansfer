"""The report of a conversion: <Name>-report.json for programs, <Name>-report.md for people."""
import json
import os
from pathlib import Path

from . import __version__
from .language import translate
from .paths import shown
from .saves import amount, described

NAMES = {"boot": "Test start", "picture": "First screen", "shaders": "Graphics effects"}  # the last one is Unity's
NOT_TESTED = "Not tested: gameplay, controls, saving and loading, later scenes, sound and videos. Play it to find out."


def summary(report):
    """{"status", "headline", "what_we_did", "whats_missing", "next_steps", "evidence", "attention"}"""
    game, checks = report.get("profile") or {}, report.get("checks") or {}
    title, engine = game.get("product") or "The game", game.get("engine_name") or "unknown"
    out = {"status": report["result"], "what_we_did": [], "whats_missing": [], "evidence": None, "attention": False,
           "next_steps": list(report.get("advice") or [])}
    if report["result"] == "failed":
        error = report.get("error") or {}
        out.update(headline=error.get("headline", "Conversion failed."), whats_missing=[error.get("message", "")])
        return out
    if report["result"] == "unsupported":
        out.update(headline=f"{title} can't be converted.", whats_missing=list(report.get("blockers") or []))
        return out
    boot = checks.get("boot") or {}
    passed, failed = boot.get("state") == "passed", [c for c in checks.values() if c.get("state") == "failed"]
    out["evidence"] = "boot-tested" if passed else "built"
    out["attention"] = bool(failed)
    out["headline"] = (f"{title} is now a Mac app, but a check found a problem." if failed else
                       f"{title} is now a Mac app." if passed else f"{title} was built as a Mac app, not tested yet.")
    out["what_we_did"] = [f"Recognised the game: {engine}"
                          + (f" {game['engine_version']}" if game.get("engine_version") else "") + ".",
                          *report.get("did", [])]
    out["whats_missing"] = [c["message"] for c in failed] + list(report.get("warnings") or [])
    save = report.get("saves") or {}
    if save.get("location"):
        place = shown(save["location"])
        out["next_steps"].insert(0, described(save) if save.get("problem") else
                                 f"The app uses the {amount(save['files'])} already in {place}. That place can be "
                                 "changed at any time." if save.get("files") else
                                 f"Saves are kept in {place}. That can be changed at any time.")
    out["next_steps"].append("Open the app and see whether it plays: a check can be wrong. The details are in the report."
                             if failed else "Open the app and play."
                             + ("" if passed else " It has only been built so far, not started."))
    return out


def write(report, json_path, md_path):
    """Write both files, or none of them when the disk is full. Returns the summary, which is also stored in the
    report."""
    report["summary"], report["converter"] = summary(report), __version__
    texts = {Path(json_path): json.dumps(report, ensure_ascii=False, indent=1, default=str) + "\n",
             Path(md_path): text(report)}
    drafts = {path.with_name(f".{path.name}.new"): path for path in texts}
    try:
        for draft, path in drafts.items():
            draft.write_bytes(texts[path].encode("utf-8", "replace"))
        for draft, path in drafts.items():
            os.replace(draft, path)
    finally:
        for draft in drafts:
            draft.unlink(missing_ok=True)
    return report["summary"]


def text(report):
    t, game, about = translate, report.get("profile") or {}, report["summary"]
    lines = [f"# {game.get('product') or t('Conversion report')}", "", t(about["headline"]), ""]
    for heading, items in (("What was done", about["what_we_did"]), ("What to know", about["whats_missing"]),
                           ("Next", about["next_steps"])):
        if items:
            lines += [f"## {t(heading)}", "", *[f"- {t(item)}" for item in items], ""]
    checks = report.get("checks") or {}
    if checks:
        lines += [f"## {t('Checks')}", ""]
        for name, check in checks.items():
            lines.append(f"- **{t(NAMES[name])}** ({t(check['state'])}): {t(check['message'])}")
        lines += ["", t(NOT_TESTED), ""]
    if report.get("app"):
        lines += [f"## {t('Files')}", "", f"- App: `{report['app']}`"]
        lines += [f"- {t('Test mode (plays without touching your saves)')}: `{report['test_mode']}`"] \
            if report.get("test_mode") else []
        lines.append("")
    facts = [("Engine", f"{t(game.get('engine_name') or '')} {game.get('engine_version') or ''}".strip()),
             ("Recognised by", t("; ").join(map(t, game.get("evidence") or []))), ("Made from", game.get("input"))]
    lines += [f"## {t('Details')}", "", *[f"- {t(name)}: {value}" for name, value in facts if value]]
    error = report.get("error") or {}
    if error.get("detail"):
        lines += ["", "```", error["detail"][:6000], "```"]
    return "\n".join(lines) + "\n"
