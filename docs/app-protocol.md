# Commands and JSON: how the app and the command line talk to the converter

All commands run as `python3 -m gametransfer.<command>` with `converter/` as the working directory. `<game>` is a file
(`.exe`, `.pck`) or a folder. With `--json` / `--progress-json`, stdout carries only JSON; everything else goes to
stderr: the log, which the app shows under "Details" together with the events. So it only has what no event says, except
for the reason in `done` when something went wrong. The base is game-porter's protocol, and events of the Unity backend
pass through unchanged.

Texts for people (`message`, `headline`, `summary`, `error`, ..., and the log, except for what other programs write there)
come in the language of `$GAMETRANSFER_LANG`: `en` or `zh-Hans`; without it the shell's language decides. Never compare
them in code: use `result`, `state`, `status`, `id`.

## preflight `<game> --json`

One object. Exit codes: 0 ready, 1 something is missing or not supported, 2 the input can't be used
(`{"ok": false, "error": "<plain text>"}`).

```
ok, can_override, requirements[], blockers[], missing_packages[], unsupported_packages[], warnings[]    as in game-porter
game: { engine "godot|rpgmaker-mv|rpgmaker-mz|nwjs|rpgmaker-xp|rpgmaker-vx|rpgmaker-ace|rpgmaker-2000|rpgmaker-2003|
                unity|...",
        engine_name, engine_version|null, support "supported|experimental|recognized",
        product (the title), company|null, app_name, can_run (true: `run` can play it without converting),
        saves (the object of `saves` below, or null), evidence[] (why it was recognised, for people),
        unity|null, backend|null, architecture|null, packed_data, shader_count|null, video_clips|null }  (Unity only)
```

`preflight --install-package <kind> <file> --json`: as in game-porter; the kinds come from `requirements[].action.kind`.

After a cancel (SIGINT, SIGTERM or SIGHUP) both answer `{"ok": false, "error": "Stopped."}` with exit code 2. A package
that was being unpacked is removed first, which can take a few seconds.

## convert `<game> <output folder> --progress-json`

Without an output folder it is the current one.

Options: `--allow-missing-packages`, `--saves <folder>` (keep the saves there), and `--test` for the test start:

- `auto` (default): without a window and without sound where the engine can do that; with a window for a few seconds
  only when that finds a problem or isn't possible. Unity's test start always has a window, and sound.
- `window`: with a window, for a look at the first screen. `quiet`: never with a window (for developers).
- `off`: none. `--no-boot-test` is the same.

`$GAMETRANSFER_TEST` has the same values and counts when neither option is given.

Events, one per line; exactly one `done`, always the last. Exit codes: 0 built (also when a check failed), 1 not
supported, 2 failed or cancelled (SIGINT, SIGTERM or SIGHUP). A cancel that comes when everything is in place already
is ignored. One that comes before the first event ends the program without a `done`; nothing was begun then.

```
{"event": "stage", "stage": "...", "message": "...", "progress": 0..1}
{"event": "check", "name": "boot|picture|shaders|files", "state": "passed|failed|unavailable|skipped", "message": "..."}
{"event": "warning", "message": "..."}
{"event": "done", "result": "built|unsupported|failed", "headline", "message", "app"|null, "report_md"|null,
 "report_json"|null, "evidence": "boot-tested|built"|null, "attention": bool, "existing_saves": [], "test_mode"|null,
 "saves": (object below)|null, "summary": {"what_we_did": [], "whats_missing": [], "next_steps": []}|null}
```

`summary` has the lists of the report in the user's language. For a `failed` conversion it is only there when it is
known what helps; `next_steps` has that, as for `unsupported`: the steps of the requirements that aren't met (`action`),
with their links. `report.json` itself is always English. It has `result`,
`profile` (`product`, ...), `summary` (`status`, `headline`, `what_we_did[]`, `whats_missing[]`, `next_steps[]`),
`warnings[]`; that of a Unity game is game-porter's own and has `steps[]` as well.

## run `<game> --progress-json`

Plays the Windows game with the Mac runtime, without making an app. Option `--saves <folder>`. Same `stage` and
`warning` events while the runtime is prepared, then `{"event": "playing", "pid": N}`, and when the game has ended
`{"event": "done", "result": "played|unsupported|failed", "headline", "message"}`. SIGINT, SIGTERM or SIGHUP closes the
game (`played`); before `playing` it is a cancel (`failed`). One more `warning` can come after the game, right before
`done`: where files are kept that the game has written beside its program. The saves are the same ones the converted app uses.

## saves `<converted .app or game> --json`

Without options it only looks. Changes, each done completely or not at all:

- `--move-to <folder>` keeps the saves in that folder from now on,
- `--default` brings them back to the normal place,
- `--use <folder>` goes on with a copy of other saves: some that were kept, the Windows game's (its folder, or one
  around it), a backup. A folder that has them deeper inside is an error; its text names the right ones. When it isn't
  certain that the game looks for them there, the `message` says what else to choose.

Existing saves are never deleted. Which folder inside the chosen one it is, and which saves count when both places have
some: [saves.md](saves.md).

```
{"ok": true, "game": "<title>", "folder": "<where the engine looks>", "location": "<where the files really are>",
 "custom": bool (the user chose the place), "exists": bool, "files": N,
 "reachable": bool (false: the chosen folder is gone, e.g. a disk not connected), "readable": bool,
 "problem": "<plain text>"|null (why the saves can't be used now),
 "moved": N (copied by this change), "kept_aside": "<path>"|null (where the saves until now are),
 "other_saves": "<path>"|null (saves that differ from the present ones: --use takes them), "message": "<plain text>"}
{"ok": false, "error": "<plain text>"}                                                    exit code 2
```

`check` and `convert` have the same object without the last four fields, unless `--saves` changed something. When saves
came with the Windows game but aren't used, because there are others, both have `other_saves` (then the game's folder);
the text about it is the `message` in `check`, and a `warning` in `convert` and `run`. SIGINT, SIGTERM or SIGHUP stops a
change; the `error` then says where the saves are.
