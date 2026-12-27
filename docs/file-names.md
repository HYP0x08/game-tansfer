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
| Finder, `ditto` on a Mac in a Western language | `äÓñ{.png` (Mac Roman) |
| the same on a Mac in Chinese | `\212\356\226{.png`: numbers, when it is no Chinese text for it (and `\` doubled) |
| the same on a Mac in Japanese | right, but `〜—−‖` where Windows has `～―－∥` |
| Python's `zipfile`, some Windows programs | `èεû{.png` (MS-DOS, code page 437; 850, 852 or 866 by country) |
| any program on a Chinese Windows PC | `婎杮.png` |

Two more habits of Finder:

- A name whose bytes happen to be valid UTF-8 is read as that, in every language: 系统 becomes `ϵͳ`, 危 becomes `Σ`.
- On a Mac in Simplified Chinese it sets the highest bit in the second byte of each character. Names from Taiwan lose
  something for good that way: 標題 becomes `夹媚`.

**A name is put right with two code pages**: the one of the PC that packed the game, and the one in which the program
read the names. `look()` finds this pair for games whose data is in Unicode (RPG Maker XP and newer; 2000 and 2003 have
[their own way](rpgmaker-2000-2003.md#file-names-and-code-pages), because their data has the same problem):

1. **Proven**: the game's data names its files. The pair that turns most of the odd names into some of these is right.
   One name is enough. When other names are right already, two are needed, so that a file nobody uses doesn't count.
2. **From the names alone**, when the data is encrypted: they are no words as they are, but consist of everyday
   characters in another code page. With 10 or more characters from East Asia (`SURE`) that is taken for certain. With
   fewer, the files get **both names** in the app: a clone takes no space, and a wrong name that nobody asks for does no
   harm. The checklist then has a warning (`need()`).

Everything happens in the copy (`put_right()`). The game's own folder is never changed; "Play without converting" makes a
temporary copy of clones when `wrong()` says that names have to be put right. The data is only read when a name has more
than a to z at all. A game with 100 MB of maps and 3,000 pictures takes 2 to 3 seconds that way.

A program's name that is garbled doesn't become the app's name: `readable()` gives the right one, or none, and then the
title counts.

Measured with names made up from macOS's own texts, 40 games for each number, "wrong" being the share of files that the
game wouldn't find. Names that were right were never changed in 13 languages.

| Names in | Data | Unpacked with | Wrong |
|---|---|---|---|
| Japanese | encrypted, 3 names or more | any of the ways above | 0 to 2 % (cp866, a Russian program: 0 to 13 %) |
| Simplified Chinese | encrypted | Western, Taiwanese or Chinese programs | 0 to 2 % |
| | | Japanese or Korean ones | 6 to 18 %: many characters don't exist there |
| Traditional Chinese | encrypted | Western, Taiwanese, Korean | 0 to 3 % |
| | | Japanese ones, or Windows in Chinese | 0 to 12 % |
| | | a Mac in Chinese | 20 to 42 %, with the data 4 to 8 % |
| Korean | encrypted | Western | 0 to 6 % |
| | | Japanese ones | 3 to 15 % |
| | | Chinese and Taiwanese ones | 80 % and 50 to 70 %: ordinary Chinese for a program. With the data 0 to 2 % |
| Russian, Turkish, Polish, German | encrypted | any | not repaired; a game in these languages has mostly English file names |
| | open, 10 names or more | any | 0 to 4 %, Russian on a Korean Mac 9 % |

What stays wrong: ① and 40 similar characters unpacked on a Mac in Japanese (they become `㈰` and the like). And when a
whole name has the bytes of a UTF-8 character that doesn't exist (透, 微, 园 and 54 others of GBK), macOS refuses it:
`ditto` says "Illegal byte sequence", and that file is missing.

A crafted archive could have numbers for `/` in a name. Only numbers from `\200` up are turned back, which is all that
Finder ever writes, so a name can't lead to another folder.

## The code page of a text

`likely_code_page(texts)` decodes the texts in each code page of East Asia and counts everyday characters: these have
first bytes of their own (`CHARACTERS`). Rarer ones count half, and what is no character there is subtracted. Then:

- **Western texts are left out first** (`_western()`). An accent there stands in a word with plain letters, never more
  than two in a row. `N° 5` in an English line is no Chinese.
- **Korean has the same bytes as everyday Chinese characters.** The most common 163 syllables tell them apart: they are
  79 % of a Korean text, and 4 % of what a Chinese one would be in Korean.
- **Russian** when nearly everything else makes words as in cp1251: `Дом`, `ДОМ` or `дом`, but not `доМ`.
- **Dots and quotes don't count**: `……` and `「` are at the same place in the Chinese and the Korean code page.

`code_page_like(raw, texts)` is better where the game has texts in Unicode: the title is in the code page in which it
consists of characters that these texts have, too. It also knows Polish, Turkish, Greek and others.

A letter in the library's name (`RGSS104J.dll`) says for which language RPG Maker was made, not the game. Most Chinese
games for RPG Maker XP were made with the Japanese one. So only `K` counts, which stands for Korean.

`as_utf8()`: one or two characters of East Asia can be valid UTF-8 as well. 学校 in GBK is `ѧУ`, two letters that no
language has side by side.

Measured with texts of macOS in single titles of 2 to 12 letters, without any other hint: wrong are 0 % of the Japanese
and Western ones, 1 % of the Russian, 1 to 3 % of the Chinese, 10 % of the Korean. Polish, Czech and Hungarian titles
stay wrong without the game's texts (`Wie¿a` for Wieża). With 20 characters or more it was wrong once in 520 trials for
Korean, and never for Japanese, both kinds of Chinese, Russian and Ukrainian. 100 lines in one of 12 other languages
were never taken for one of these (720 trials).
