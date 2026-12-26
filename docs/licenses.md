# Licenses: what is ours, what is downloaded, what ends up in a converted game

An engineering inventory, not legal advice.

| What | License | In this repository | In a converted game |
|---|---|---|---|
| Our code (`app/`, `converter/`, `scripts/`, `docs/`) | GPL 3.0, `LICENSE` | yes | the small scripts next to the game's own |
| game-porter (`engines/unity/`) | MIT, notices in `engines/unity/LICENSE` and `THIRD_PARTY_NOTICES.txt` | yes, unchanged | see `engines/unity/docs/LICENSES.md` |
| NW.js (Chromium, Node.js) | MIT, BSD and others; `credits.html` in it lists them | no, downloaded from nwjs.io | RPG Maker MV/MZ: yes |
| mkxp-z | GPL 2.0 or later; our build GPL 3.0 or later, because it contains OpenSSL | no, built from its source | RPG Maker XP/VX/VX Ace: yes |
| EasyRPG Player | GPL 3.0 or later | no, downloaded from easyrpg.org | RPG Maker 2000/2003: yes |
| EasyRPG's free RTP | CC BY 4.0, some files CC0 or OGA-BY (`AUTHORS.md` in it) | no, downloaded from its GitHub | RPG Maker 2000/2003 that rely on the RTP: yes |
| Godot's official Mac program | MIT, and the licenses it lists itself | no, downloaded from godotengine.org's GitHub | Godot: yes |
| Unity's Mac player | Unity's terms, proprietary | never | Unity: yes |
| The game | its makers' | never | yes |
| RPG Maker's runtime packages (RTP) | Gotcha Gotcha Games' / KADOKAWA's terms | never | XP/VX/VX Ace: when the user has one and the game needs it. 2000/2003: no, it stays in the user's Library |

What follows from this:

- **Only take in code whose license goes with the GPL 3.0** (MIT, BSD, Apache 2.0, LGPL, GPL 3.0 or "2.0 or later"), and
  keep its notice. `engines/unity/` stays under its own MIT license.
- **Converted games stay private.** They contain the game, and an engine under its own terms.
- mkxp-z and EasyRPG Player are under the GPL. Whoever passes on a program that contains them has to pass on their source
  code as well. We don't pass them on: they are downloaded or built on the user's own Mac. A release of this project
  that ships a ready-built mkxp-z has to come with its exact source and build script.
- Nothing here removes or gets around copy protection, and none of it may be used that way.
