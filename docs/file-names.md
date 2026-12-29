# File names and texts in another country's code page

`converter/gametransfer/filenames.py`. Old Windows programs write texts as bytes, in the code page of the country, and
hardly ever say which one it is. A game from Japan or China has two problems with that on a Mac:

- its **title** in `Game.ini` or `RPG_RT.ini` becomes the name of the app, of its window and of the save folder;
- its **file names** in a .zip archive are bytes, too, and every program for unpacking guesses differently. The game
  then looks for `基本.png`, finds `äÓñ{.png`, and stops.

## Garbled file names

This is the normal case for old games from East Asia, not an exception:

| Unpacked with | What becomes of `基本.png` |
|---|---|
| Finder, `ditto` on a Mac in a Western language, Hebrew, Arabic or Vietnamese | `äÓñ{.png` (Mac Roman) |
| the same in Russian, Polish, Czech, Greek, Croatian, Romanian, … | other letters: each has a code page of its own (`mac_cyrillic`, `mac_latin2`, `mac_greek`, …) |
| the same on a Mac in Chinese | `\212\356\226{.png`: numbers, when it is no Chinese text for it (and `\` doubled) |
| the same on a Mac in the game's own language | right, except for a few signs and rare characters: next section |
| Python's `zipfile`, some Windows programs | `èεû{.png` (MS-DOS, code page 437; 850, 852 or 866 by country) |
| any program on a Chinese Windows PC | `婎杮.png` |
| Windows itself in Europe, when it **packs** a .zip | names in MS-DOS's code page (850, 852, 866, …), though the game's data is in the one of Windows |

Two more habits of Finder:

- A name whose bytes happen to be valid UTF-8 is read as that, in every language: 系统 becomes `ϵͳ`, 危 becomes `Σ`.
- On a Mac in Simplified Chinese it sets the highest bit in the second byte of each character. Names from Taiwan lose
  something for good that way: 標題 becomes `夹媚`.

**A Mac in the game's own language changes names, too.** Apple's code pages aren't the ones of Windows (`APPLE`):

| | Windows | Mac |
|---|---|---|
| Japan | `～ ― － ∥`, ① to ⑳, Ⅰ to Ⅹ | `〜 — − ‖`, ㈰ and the like |
| China | `～ …`, 瞭 戦 and others that only GBK has | `〜 ⋯`, another character (掺 for 瞭) or numbers |
| Taiwan | `… ‧` | `⋯ ·` |
| Korea | `∼ ―` | `〜 —` |

So one ～ or … in a Chinese game is enough to make it stop on a Chinese Mac. (Measured with `ditto` in 16 languages and
with macOS's own decoder. Thai and Hindi have tables that Python lacks, and in Farsi `ditto` unpacked nothing.)

**Three things that bytes need on the way back** (`as_bytes()`):

- **Never NFC.** Korea's code page has 268 Chinese characters twice, for different readings (U+F900 to U+FAFF). A disk
  keeps each as it was written, `unicodedata.normalize("NFC", …)` doesn't, and then their bytes are gone. `composed()`
  leaves them alone, and only puts ガ together. (NFC also changes U+2F800 to U+2FA1D, but no code page here has those.)
- **Private characters are bytes.** U+E000 and up stand for the user's own characters, counted through from the first row
  of that area. Bytes that have no character at all become the control character with their number (0x81 is U+0081).
  Without these two points 23 to 28 % of the names that a Korean Mac had read were lost.
- **Japan's code page has some characters twice** (`TWICE`): 﨤 can be FB B3 or EE 97. Both are tried, and the one that
  makes a word is taken.

**ガ, é and 각 are one character on Windows, and one or several on a Mac.** The disk (APFS) keeps what a program writes
and finds the file either way; HFS+ always takes them apart. Unpacking the same .zip file, `ditto` and `unzip` left them in
one piece and `tar` didn't (macOS 26.2). So whoever compares names has to put them together first: `composed()` here,
`files.js` for MV and MZ, `saves.rb` and, since `gt3`, mkxp-z itself for XP, VX and VX Ace. EasyRPG Player always did
(tried with Japanese, Korean and Western names in both forms). APFS itself takes many more for the same name: É and é,
Σ and ς, ß and ss, U+F914 and U+6A02 (樂). But it lists each name as it was written, and a character that can't be seen
(U+200C, U+200D, U+202A) counts, also in the name of a folder: see
[RPG Maker XP, VX and VX Ace](rpgmaker-xp-vx-ace.md#pitfalls).

**A name is put right with two code pages**: the one of the PC that packed the game, and the one in which the program
read the names. `look()` finds this pair for games whose data is in Unicode (RPG Maker XP and newer; 2000 and 2003 have
[their own way](rpgmaker-2000-2003.md#file-names-and-code-pages), because their data has the same problem):

1. **Proven** (`_proven()`): the game's data names its files. The pair that turns most of the odd names into some of these
   is right. **First the pair with the same code page twice**, a Mac in the game's own language: it can only change what
   macOS itself has altered, so one name is enough. For two different ones it takes two names when others are right
   already, so that a file nobody uses doesn't count, and single characters prove nothing then: a game in which the
   player types a name has every kana in its data, and 五 in GBK has the bytes of き in Big5.
2. **From the names alone** (`_guessed()`), when the data is encrypted: they are no words as they are, but consist of
   everyday characters in another code page. Signs that every language has (`SIGNS`: ① Ⅱ ♥ ² and emoji) say nothing. Two
   thirds of the names are enough, because games from China and Korea often have music with Japanese names. For the same
   reason kana say nothing against Chinese or Korean. And when more than a quarter of the names are all in kana or all
   in Russian letters (`PLAIN`), nobody has read them in a code page of East Asia: garbled names have such letters only
   among Chinese characters. With 10 or more characters from East Asia (`SURE`) the checklist says that the names
   are put right, with fewer it has a warning (`need()`). Either way the files have **both names** in the app
   (`names_guessed`): a wrong name that nobody asks for does no harm, and a guess that is wrong doesn't take a right name
   away. The second file is a clone, which takes no space on APFS. On other disks (exFAT, HFS+) it is a copy.
3. **What can't be put right** (`left()`) is named in the checklist, too.

Everything happens in the copy (`put_right()`). The game's own folder is never changed; "Play without converting" makes a
temporary copy of clones when `wrong()` says that names have to be put right. The data is only read when a name has more
than a to z at all. A game with 100 MB of maps and 3,000 pictures takes 2 to 3 seconds that way.

A program's name that is garbled doesn't become the app's name: `readable()` gives the right one, or none, and then the
title counts.

**Right names stay.** 27,600 made-up games in 23 languages, a third of the names with signs such as ～ ① ♥ ’, the data
complete, half of it, nearly nothing or encrypted: in none was a right name replaced. In one of 200 a name was doubted,
so that the file has both; many of these are names with `—` or `·`, which may well come from a Mac.

**Right names in two languages**, encrypted, are harder: 40 games for each of 6, 12 and 30 names, a fifth to 70 % of
them in the second language. Korean or Chinese with kana, Taiwanese or Russian with Japanese, Russian with German: no
name was taken for a garbled one. In 480 games each, that happened in 3 Korean ones with other Japanese names, in 4
Chinese ones with Korean names and in 1 German one with Japanese names. (Without the rules about kana: in up to 32 of 40
Korean games with kana.) The game still finds these files, because they have both names, but the checklist is wrong.

**Garbled ones**, unpacked in 17 ways with macOS's own decoder, 14 games for each number, a tenth of the names with signs.
"Wrong" is the share of files that the game wouldn't find:

| Names in | Data | Unpacked with | Wrong |
|---|---|---|---|
| Japanese | open | any | 0 to 2 % |
| | encrypted, 12 names or more | any | 0 to 1 % |
| | encrypted, 3 to 6 names | any | 0 to 7 %, a Mac in Russian 19 to 31 % |
| Simplified Chinese | open | any | 0 to 5 % |
| | encrypted, 12 names or more | any | 0 to 6 % |
| | encrypted, 3 names | any | 0 to 5 %, a Japanese PC 19 % |
| Traditional Chinese | open | any but these two | 0 to 5 % |
| | open | a Mac in Chinese, a Mac in Korean | 5 to 7 %, 15 to 33 %: something is lost there |
| | encrypted | any but these two | 0 to 11 %, with 3 to 6 names from a Chinese PC 19 to 23 % |
| | encrypted | a Mac in Chinese, a Mac in Korean | 21 to 24 %, 18 to 62 %; the files have both names |
| Korean | open, 10 names or more | any | 0 to 1 % |
| | encrypted, 12 names or more | any | 0 to 5 % |
| | encrypted, 3 names | any | 0 to 21 % |
| Russian, German, Polish, Turkish | open, 10 names or more | any | 0 to 11 %, mostly 0 to 3 % |
| | encrypted | any | not repaired; a game in these languages has mostly English file names |

What stays wrong: Japanese names among Chinese ones, encrypted, on a Mac in Chinese, when they have no character that
GBK lacks (オープニング, and the checklist says so). ㈱ ㈲ ㈹ on a Mac in Japanese, where ㉀ and others share their number.
And when a whole name has the bytes of a UTF-8 character that doesn't exist (透, 微, 园 and 54 others of GBK), macOS
refuses it: `ditto` says "Illegal byte sequence", and that file is missing.

A crafted archive could have numbers for `/` in a name. Only numbers from `\200` up are turned back, which is all that
Finder ever writes, so a name can't lead to another folder.

## The code page of a text

`likely_code_page(texts)` decodes the texts in each code page of East Asia and counts everyday characters: these have
first bytes of their own (`CHARACTERS`). Rarer ones count half, and what is no character there is subtracted. Then:

- **Western texts are left out first** (`_western()`). An accent there stands in a word with plain letters, never more
  than two in a row. `N° 5` in an English line is no Chinese.
- **Kana in a Korean text are left out**: they are the names of its music, and no everyday Korean.
- **Korean has the same bytes as everyday Chinese characters.** The most common 163 syllables tell them apart: they are
  79 % of a Korean text, and 4 % of what a Chinese one would be in Korean.
- **Russian** when nearly everything else makes words as in cp1251: `Дом`, `ДОМ` or `дом`, but not `доМ`, and none with
  a Latin letter beside it, as in Turkish.
- **Dots and quotes don't count**: `……` and `「` are at the same place in the Chinese and the Korean code page.

`european(texts)` tells the code pages of Europe apart when it is none of these, by the letters with accents that each
language has (`EUROPE`). Its second answer is whether that is clear: with ten such letters it was never wrong. It matters
most for RPG Maker 2000 and 2003, where the player has to be told, and a wrong guess spoils every text of the game: á and
ö are the same byte in Hungarian and in German, but ő becomes õ.

`code_page_like(raw, texts)` is better where the game has texts in Unicode: the title is in the code page in which it
consists of characters that these texts have, too. It also knows Polish, Turkish, Greek and others.

A letter in the library's name (`RGSS104J.dll`) says for which language RPG Maker was made, not the game. Most Chinese
games for RPG Maker XP were made with the Japanese one. So only `K` counts, which stands for Korean.

`as_utf8()`: one or two characters of East Asia can be valid UTF-8 as well. 学校 in GBK is `ѧУ`, two letters that no
language has side by side.

A translated game often keeps its Japanese title. `title()` finds out by the kana: they are no Chinese and no Korean
text. 灯台の夜 is right in a Chinese game that way; a title without kana isn't.

Measured with texts of macOS in single titles, without any other hint: wrong are 0 % of the Japanese and Western ones, 1 %
of the Turkish, 2 % of the Russian, 1 to 3 % of the Chinese, 10 % of the Korean, 11 % of the Hungarian, 16 % of the
Czech, 29 % of the Polish, 70 % of the Romanian (`Listã` for Listă: Portuguese has this letter).

With 20 characters or more it was wrong once in 520 trials for
Korean, and never for Japanese, both kinds of Chinese, Russian and Ukrainian. 100 lines in one of 12 other languages
were never taken for one of these (720 trials).
