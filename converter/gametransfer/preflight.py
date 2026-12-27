"""Check a Windows game before converting it.

    python3 -m gametransfer.preflight <game> [--json]
    python3 -m gametransfer.preflight --install-package KIND FILE [--json]

Reads only. The JSON object and the exit codes are described in docs/app-protocol.md.
"""
import subprocess
import sys
import traceback

from . import cancel, detect, saves
from .cli import command, parser, typed
from .language import any_terminal, print_json, translate
from .model import InputError, Need, TransferError
from .paths import load_config


def check_mac():
    """Raise InputError on a Mac with an Intel processor: most of the Mac engines used here don't run on it."""
    try:
        done = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True,
                              timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return
    if done.stdout.strip() != "1":
        raise InputError("Game Transfer needs a Mac with an Apple chip (M1 or newer).")


def describe(game, backend):
    """The "game" object of the JSON."""
    out = {"engine": game.engine, "engine_name": game.engine_name, "engine_version": game.engine_version,
           "support": game.support, "product": game.title, "company": game.company, "app_name": game.app_name,
           "can_run": hasattr(backend, "run") and not game.problems, "saves": None, "evidence": game.evidence,
           "unity": None, "backend": None, "architecture": None, "packed_data": False, "shader_count": None,
           "video_clips": None}
    spec = backend.saves(game) if backend and not game.problems else None
    if spec:
        out["saves"] = dict(saves.look(spec.folder), **saves.left_out(spec, game.folder))
    return out


def checklist(game, backend, config):
    """[Need]: what the backend says, and the game's own problems as lines that can't be overridden."""
    needs = [Need(f"problem-{i + 1}", game.engine_name, "engine", "unsupported", text)
             for i, text in enumerate(game.problems)]
    return needs + ([] if backend is None or game.problems else backend.needs(game, config))


def result(game, needs):
    """The part of the JSON that follows from the checklist."""
    def texts(test):
        return [need.summary for need in needs if test(need)]
    blocking = [need for need in needs if need.blocking]
    return {"ok": not blocking, "can_override": bool(blocking) and all(need.overridable for need in blocking),
            "requirements": [need.as_json() for need in needs],
            "blockers": texts(lambda n: n.blocking and not n.overridable),
            "missing_packages": texts(lambda n: n.status == "missing" and n.overridable),
            "unsupported_packages": texts(lambda n: n.status == "unsupported" and n.overridable),
            "warnings": texts(lambda n: n.status == "warning")}


def steps(needs):
    """What the user can do about the lines of the checklist that aren't ready, as texts. needs: as in the JSON."""
    out = []
    for action in [need["action"] for need in needs if need["status"] != "ready" and need["action"]]:
        out.append(action["instructions"])
        if action["url"]:
            out.append(f"More about this: {action['url']}")
    return list(dict.fromkeys(out))  # one step can be right for several


def preflight(path, config=None):
    check_mac()
    game, backend = detect.identify(path)
    about = describe(game, backend)
    if backend is not None and hasattr(backend, "preflight") and not game.problems:  # Unity: game-porter's own check
        out = backend.preflight(game)
        about.update({k: v for k, v in out.get("game", {}).items() if k not in ("product", "company")})
        return dict(out, game=about)
    needs = checklist(game, backend, config if config is not None else load_config())
    return dict(result(game, needs), game=about)


def install_package(kind, path):
    """Add a file that the user downloaded (requirements[].action.kind). Returns the JSON object."""
    from . import engines
    for backend in engines.backends():
        if kind in getattr(backend, "PACKAGES", ()):
            return backend.install_package(kind, path)
    raise InputError(f"Nothing here needs a package called {kind}.")


def main(argv=None):
    ap = parser("check", "<game>", "Check a Windows game before converting it.")
    ap.add_argument("game", nargs="?", help="the game's .exe or its folder")
    ap.add_argument("--install-package", nargs=2, metavar=("KIND", "FILE"), help="add a file the game needs")
    ap.add_argument("--json", action="store_true")
    args = typed(ap, argv)
    if args.game and args.install_package:
        ap.error("give a game, or --install-package KIND FILE")
    any_terminal()
    cancel.on_signals()
    try:
        out = install_package(*args.install_package) if args.install_package else preflight(args.game)
    except TransferError as exc:
        out = {"ok": False, "error": str(exc)}
    except KeyboardInterrupt:
        out = {"ok": False, "error": "Stopped."}
    except Exception as exc:  # whatever it is, the app has to get an answer
        traceback.print_exc()
        out = {"ok": False, "error": f"Something unexpected went wrong: {type(exc).__name__}: {exc}"}
    cancel.no_more()
    if args.json:
        print_json(out)
    else:
        print(readable(out, args.game))
    return 2 if "error" in out else 0 if out["ok"] else 1


def readable(out, chosen=None):
    """The result as text for the command line. chosen: what was typed as the game."""
    if "error" in out:
        return translate(out["error"])
    if "game" not in out:
        return translate(out.get("message") or "Added.")
    game = out["game"]
    lines = [f"{game['product']}: {translate(game['engine_name'])} {game['engine_version'] or ''}".rstrip()]
    marks = {"ready": "ok", "missing": "missing", "unsupported": "not possible", "warning": "note", "optional": "note"}
    for need in out["requirements"]:
        name = "" if need["summary"].startswith(need["name"]) else f"{translate(need['name'])}: "
        lines.append(f"  [{translate(marks[need['status']])}] {name}{translate(need['summary'])}")
        todo, action = steps([need]), need["action"]
        if todo and action["accept_extensions"]:  # in the app that is a button
            todo.append(f"To add the file: {command('check', '--install-package', action['kind'], 'FILE')}")
        lines += [line for line in ("      " + translate(text) for text in todo) if line not in lines]
    now = game["saves"]
    if now:
        lines.append("  " + translate(saves.described(now)))
        if now.get("other_saves"):
            way = saves.instead(now, now, chosen or now["other_saves"])
            lines += ["  " + translate(now["message"]), "  " + translate(way)]
    lines.append(translate("Ready to convert." if out["ok"] else "Can be converted without the parts above "
                           "(--allow-missing-packages)." if out["can_override"] else "Can't be converted."))
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
