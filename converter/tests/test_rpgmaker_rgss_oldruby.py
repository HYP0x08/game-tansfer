"""RPG Maker XP, VX and VX Ace: scripts that were written for an old Ruby (rpgmaker_rgss_oldruby.rb). All made up here.

TextTests compares scripts before and after, with macOS's own Ruby. OldGameTests plays small games in the real engine,
like EngineTests in test_rpgmaker_rgss.py: without a window and without sound."""
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

import test_rpgmaker_rgss as base
from gametransfer import run
from gametransfer.engines import rpgmaker_rgss as rgss

SAME = None
# (what a script has, what has to be there afterwards), for games of XP and VX. VX Ace's own Ruby can't read any of these,
# just like today's.
WORDS = [
    # a space before brackets, where Ruby says that it can't read it
    ("place (3, 4)\nx = [size ()]", "place(3, 4)\nx = [size()]"),
    ("def show (*list) draw (*list) end", "def show(*list) draw(*list) end"),
    ("eval('show (*list)')\nplace (3, 4)\nx = 'twice (*2)'", "eval('show(*list)')\nplace(3, 4)\nx = 'twice (*2)'"),
    ("a (1, 2) if b (3)\nc (d), e\nx = f (:a => 1)", "a(1, 2) if b(3)\nc (d), e\nx = f(:a => 1)"),
    ("place (3, 4)\nx = 'place (3, 4)' # place (3, 4)", "place(3, 4)\nx = 'place (3, 4)' # place (3, 4)"),
    ("def f (a, b) super (a, b) + yield (a, b) if (a) and (b) end\ng (3, 4) if defined? (h)",
     "def f (a, b) super(a, b) + yield(a, b) if (a) and (b) end\ng(3, 4) if defined?(h)"),
    ("f ()\ng (\n  *a)\nh ( &b)\nf ([1, 2]) + 3", "f()\ng(\n  *a)\nh( &b)\nf ([1, 2]) + 3"),
    ("x = f\\\n(1) + a[(2) + 1]\ng (3, 4)", "x = f\\\n(1) + a[(2) + 1]\ng(3, 4)"),
    # where a statement begins, name (1) + 2 meant what it means today
    ("f (1) + 2; f (1) + 2; g (3, 4)", "f (1) + 2; f (1) + 2; g(3, 4)"),
    ("\nf (1) + 2 # x\nf (1) + 2\n=begin\n=end\nf (1) + 2\ng (3, 4)",
     "\nf (1) + 2 # x\nf (1) + 2\n=begin\n=end\nf (1) + 2\ng(3, 4)"),
    ("x = (f (1) + 2); x = [f (1) + 2, Integer (3) + 4]; g (3, 4)",
     "x = (f (1) + 2); x = [f(1) + 2, Integer(3) + 4]; g(3, 4)"),
    # a colon
    ("case n\nwhen 1: a\nwhen 2:b\nend", "case n\nwhen 1 then a\nwhen 2 then b\nend"),
    ("if a: b elsif c: d else e end", "if a then b elsif c then d else e end"),
    ("while a:\nb\nend\nfor n in c: d end\nunless a: b end\nuntil a: b end",
     "while a do\nb\nend\nfor n in c do d end\nunless a then b end\nuntil a do b end"),
    ("begin\na\nrescue Oops: b\nend", "begin\na\nrescue Oops then b\nend"),
    ("if a ? b : c: d end\nx = a ? 'b: c' : d", "if a ? b : c then d end\nx = a ? 'b: c' : d"),
    ("if x[:a]: {:b => 'when 1: c'} end # when 1: d", "if x[:a] then {:b => 'when 1: c'} end # when 1: d"),
    ("case n\nwhen A::B: 1\nwhen 'c': 2\nend", "case n\nwhen A::B then 1\nwhen 'c' then 2\nend"),
    ("if a.b c: d end\nif a.b 'c': d end", "if a.b c then d end\nif a.b 'c' then d end"),
    ("x = a ? :if : b\nif c == ':' || c == :d: e end", "x = a ? :if : b\nif c == ':' || c == :d then e end"),
    # brackets, blocks and texts in front of it
    ("if [a ? 1 : 2, b] == c: d end\nif {1 => (a if b)}[c]: d end",
     "if [a ? 1 : 2, b] == c then d end\nif {1 => (a if b)}[c] then d end"),
    ("if a { |b| b ? 1 : 2 }: c end\nif a { |b|\nc = b\nc }: d end",
     "if a { |b| b ? 1 : 2 } then c end\nif a { |b|\nc = b\nc } then d end"),
    ("if \"#{a ? 1 : 2}\" == b: c end\nif a && # b\nc: d end",
     "if \"#{a ? 1 : 2}\" == b then c end\nif a && # b\nc then d end"),
    # a condition that ended without one
    ("if a\nb { if c: d end }\nend\nif a; b { if c: d end } end", "if a\nb { if c then d end }\nend\n"
                                                                 "if a; b { if c then d end } end"),
    ("if a then b { if c: d end } end\nwhile a do b { if c: d end } end",
     "if a then b { if c then d end } end\nwhile a do b { if c then d end } end"),
    ("if a # b\nc { if d: e end }\nend\nif a: b { if c: d end } end",
     "if a # b\nc { if d then e end }\nend\nif a then b { if c then d end } end"),
    # Behind an error Ruby takes "/2; d = '/" for a pattern here, and what is behind that for code
    *(("a = 4\ndef b\nplace (1, 2)\nend\nc = a /2" + text, "a = 4\ndef b\nplace(1, 2)\nend\nc = a /2" + text)
      for text in ("; d = '/; place (1, 2)'", " # /; place (1, 2)", "\n=begin\n/; place (1, 2)\n=end")),
    ("if a: b end\nx = \"#{f (1, 2)}: g (1, 2)\"", "if a then b end\nx = \"#{f(1, 2)}: g (1, 2)\""),
    ("if a:\n1\nend\nf (1) + 2\nx = f (1) + 2", "if a then\n1\nend\nf (1) + 2\nx = f(1) + 2"),
    ("b f (1) + 2\nb 1,\ng (3, 4)", "b f(1) + 2\nb 1,\ng(3, 4)"),
    ("a = 1 +\nf (1) + 2\nb = 1 \\\n + f(1)", "a = 1 +\nf(1) + 2\nb = 1 \\\n + f(1)")]
# The same for games of XP, VX and VX Ace
EVERYWHERE = [
    # words where they do nothing, or where the game never gets to
    ("def a(b)\nreturn b if b\nelse\nreturn 0\nend", "def a(b)\nreturn b if b\n;\nreturn 0\nend"),
    ("def a(b)\nnext if b == 1\n1.times { next }\nend",
     "def a(b)\nGameTransfer::OldRuby.outside if b == 1\n1.times { next }\nend"),
    ("callcc { |$back| }\nstart", "nil\nstart"),
    # In VX Ace a comma could be the last thing in a call without brackets
    ("a { b 1,\n}\nif a\n  b 1, # c\nelse\n  b '1, # c', :d => 2,\n\n  # e,\nend",
     "a { b 1\n}\nif a\n  b 1 # c\nelse\n  b '1, # c', :d => 2\n\n  # e,\nend"),
    # bytes in a pattern: the characters that they begin, and the marks of message scripts
    (r"A = /[\x00-\x1f\x7f-\x9f]/", r"A = /[\x00-\x1f\x7f-\x7f\u{f0080}-\u{f009f}]/"),
    (r"A = /[\x80-\xff]/", r"A = /[\u{f0080}-\u{f00ff}\u0080-\u{effff}]/"),
    (r"A = /(b)[\200-\377]\1/", r"A = /(b)[\u{f0080}-\u{f00ff}\u0080-\u{effff}]\1/"),
    (r"A = /[\x80-\xFF]\[.+?\]/", r"A = /[\u{f0080}-\u{f00FF}]\[.+?\]/"),
    (r"A = /[^\x20-\x7E\x85\xA0-\xFF]\[/", r"A = /[^\x20-\x7E\u{f0085}\u{f00A0}-\u{f00FF}\u0080-\u{effff}]\[/"),
    # a, a.b = ...
    ("a, a.b = c, d", "a, PLACE { |new| a.b = new }.value = c, d"),
    ("$a, x, y[$a] = 1, 2, 3", "$a, x, PLACE { |new| y[$a] = new }.value = 1, 2, 3"),
    ("a.b, a.b.c = 1, 2\na[0], a[0].b = 1, 2", "a.b, PLACE { |new| a.b.c = new }.value = 1, 2\n"
                                               "a[0], PLACE { |new| a[0].b = new }.value = 1, 2"),
    ("a[0], a[1] = a[1], a[0]\nb, c.d = 1, 2\n*a = b", SAME),
    # rescue behind x.y -= z
    ("x.y -= z rescue nil\nx[1] += z rescue 5", "(x.y -= z ) rescue nil\n(x[1] += z ) rescue 5"),
    ("x.y -= (z = 1) rescue nil", "(x.y -= (z = 1) ) rescue nil"),
    ("x.y += (z rescue 1)\nx.y = z rescue nil\nx.y -= 1; a rescue nil\nx.y -= z", SAME),
    # @@x outside of every class
    ("@@a = 1", "class Object;private;@@a = 1\nend"), ("a = @@b", "class Object;private;a = @@b\nend"),
    ("class << A\n@@a = 1\nend", "class Object;private;class << A\n@@a = 1\nend\nend"),
    ("=begin\n@@b\n=end\ndef a() @@a end", "class Object;private;\n=begin\n@@b\n=end\ndef a() @@a end\nend"),
    ("# encoding: utf-8\n@@a = 'é'", "# encoding: utf-8\nclass Object;private;@@a = 'é'\nend"),
    ("class A\n@@a = 1\ndef a() @@a end\nend\nmodule B; class << self; @@c = 1 end end", SAME),
    ("x = $a ? 1 : 2 # @@a", SAME), ("x = 1\nputs [x].inspect", SAME)]
# The same for games of XP and VX. In VX Ace all of these mean what they mean today.
ONLY_OLD = [
    ("x = f (1) + 2\ny = f (1), 2", "x = f(1) + 2\ny = f(1), 2"),
    ("f (1) + 2\nx.f (1) + 2\n[1].each { f (1) + 2 }", "f (1) + 2\nx.f(1) + 2\n[1].each { f(1) + 2 }"),
    ("h (x.f (1).g, 2)", "h(x.f(1).g, 2)"),
    # Where a statement began for Ruby 1.8: not behind these words, not even in the next line
    ("if a\nf (1) + 2\nelse\nf (1) + 2\nend\nf (1) + 2", "if a\nf (1) + 2\nelse\nf(1) + 2\nend\nf (1) + 2"),
    ("def a(b, c = (1))\n\n# d\nf (1) + 2\nf (1) + 2\nend", "def a(b, c = (1))\n\n# d\nf(1) + 2\nf (1) + 2\nend"),
    ("def a.==(b)\nf (1) + 2\nend\nb.each do |c|\nf (1) + 2\nend",
     "def a.==(b)\nf(1) + 2\nend\nb.each do |c|\nf(1) + 2\nend"),
    ("def a\nf (1) + 2\nend\nb(c)\nf (1) + 2\nb = /c/\nf (1) + 2\nb = <<C\nC\nf (1) + 2\nb = 1; f (1) + 2", SAME),
    ("def a.b\nf (1) + 2\nend\nb f (1) + 2", "def a.b\nf (1) + 2\nend\nb f(1) + 2"),
    ("x = f ()\ny.g ()\nf ()\nx = f 1, 2\ny.g 3, 4", "x = f()\ny.g()\nf()\nx = f 1, 2\ny.g 3, 4"),
    ("x = f (1)\nf (1), 2\ny = z + (1) * 2", SAME),
    ("if f (a) == 1 then b end\nx = f (a) ? 1 : 2", "if f(a) == 1 then b end\nx = f(a) ? 1 : 2"),
    ("def a(b)\nx = super (b) + 1\ny = yield (b) - 1\ndefined? (b) && x\nend",
     "def a(b)\nx = super(b) + 1\ny = yield(b) - 1\ndefined?(b) && x\nend"),
    ("x += y rescue 5\nz { a = 1; b { a -= c rescue 6 } }", "(x += y ) rescue 5\nz { a = 1; b { (a -= c ) rescue 6 } }"),
    ("a = *b\nc(*b)", "a = ONE(*b)\nc(*b)"), ("a, b = *c\nd = [*e]\nf = [1, *g]", SAME),
    ("a.b = *c[0].d\nx[1] = *y", "a.b = ONE(*c[0].d)\nx[1] = ONE(*y)"),
    ("class A\n@a = *b\n@@a = *b\nA = *b\n$a = *b\nend\nc { d = *b; e { d = *b } }",
     "class A\n@a = ONE(*b)\n@@a = ONE(*b)\nA = ONE(*b)\n$a = ONE(*b)\nend\nc { d = ONE(*b); e { d = ONE(*b) } }"),
    ("def a() return *b if c; return *d end\ndef e() return 1, *b end",
     "def a() return ONE(*b) if c; return ONE(*d) end\ndef e() return 1, *b end"),
    ("proc { |a| return a }", "proc { |a| lambda { return a }.call }"),
    ("x = proc do |a, b|\n  return 1 if a\n  2\nend", "x = proc do |a, b| lambda {\n  return 1 if a\n  2\n}.call end"),
    ("proc { |a| b.each { |c| return c } }", "proc { |a| lambda { b.each { |c| return c } }.call }"),
    ("proc { |a| a + 1 }\nlambda { |a| return a }\na.each(&proc { |b| return b })\nproc {\n|a| return a }\nproc { }\n"
     "proc { lambda { return 1 }; def b(c) return 2 if c; 3 end; def a.b(c) return 2 if c; 3 end }", SAME),
    ("x = proc { |a| return f (a) + 1 }", "x = proc { |a| lambda { return f(a) + 1 }.call }"),  # two at one place
    ("eval(Zlib::Inflate.inflate(x[2])) # é\nZlib::Inflate.inflate(y)",
     "eval(GameTransfer::OldRuby.unpacked(x[2])) # é\nZlib::Inflate.inflate(y)"),
    ("t.gsub!(/a/) { \"\\x83[#{$1}]\" }\nif c == \"\\203\" then x = \"\\x89PNG\" end",
     "t.gsub!(/a/) { \"\\u{f0083}[#{$1}]\" }\nif c == \"\\u{f0083}\" then x = \"\\x89PNG\" end"),
    ("t.sub(/a/, \"\\x84[1]\")\nif c != \"\\x85\" then d end\n\"\\x85<\"",
     "t.sub(/a/, \"\\u{f0084}[1]\")\nif c != \"\\u{f0085}\" then d end\n\"\\u{f0085}<\""),
    ("x = \"\\x83[\" + [5].pack(\"C\")", SAME),  # nobody looks for that one
    # the size of a text was the number of its bytes: where it becomes a width, or the number of Chinese characters
    ("x = a.size * 12 + 5\ny = b * (5 - c.length()/3)",
     "x = a.game_transfer_size * 12 + 5\ny = b * (5 - c.game_transfer_length()/3)"),
    ("x = [a.size, (b.size + 1) / 2].max * -c.size\ny = a.size / 3 * 8", "x = [a.game_transfer_size, "
     "(b.game_transfer_size + 1) / 2].max * -c.game_transfer_size\ny = a.game_transfer_size / 3 * 8"),
    ("x = a.height * b.size\ny = 2 * a.\n  size", "x = a.height * b.game_transfer_size\n"
                                                 "y = 2 * a.\n  game_transfer_size"),
    ("x = a[0, a.size - 1]\ny = a.size / 2 + a.size % 3 * 2\nz = a.size(1) * 2 + a.b(c.size) * 2 + [a.size][0] * 2",
     SAME),
    # a function that counts three bytes for each Chinese or Japanese character: all pieces and sizes of that text
    ("def a(b) b[3, 3] == '字' && b.slice(6, b.size - 6) + b[0..2] + b[0] + b.c + c[0, 3] + c.size end\nb.length",
     "def a(b) b.BYTES[3, 3] == '字' && b.BYTES.slice(6, b.BYTES.size - 6) + b.BYTES[0..2] + b[0] + b.c + c[0, 3] + "
     "c.size end\nb.length"),
    ("def a.b() c.d[0, 6] != \"漢字\"; def e() c.d.size end; c.d.length end\nc.d.size\nf.slice(0, 3) == '字'",
     "def a.b() c.d.BYTES[0, 6] != \"漢字\"; def e() c.d.size end; c.d.BYTES.length end\nc.d.size\n"
     "f.BYTES.slice(0, 3) == '字'"),
    ("a = b\nx = \"#{a [0, 3] == '字'}\" + (a)[3, 3] + a\\\n[3, 3]\na.\n  size\na .size * 5",
     "a = b\nx = \"#{a.BYTES[0, 3] == '字'}\" + (a)[3, 3] + a\\\n[3, 3]\na.BYTES.\n  size\n"
     "a.BYTES .game_transfer_size * 5"),
    ("a[3, 2] == '字'; a[3, b] == '字'; a[3, 3] == 'abc'; a[3, 3] < '字'; a[3] == '字'; a.b(3, 3) == '字'; a.size", SAME),
    # a number for each byte
    ("x = a[i]\nif x < 0x80 || x == ?b || a[i] != ?c || a[i] == 'd' then a[i, 1] + a[/e/] end\na.length\ny == ?f",
     "x = a.BYTES[i]\nif x < 0x80 || x == ?b.ord || a.BYTES[i] != ?c.ord || a.BYTES[i] == 'd' then "
     "a.BYTES[i, 1] + a.BYTES[/e/] end\na.BYTES.length\ny == ?f"),
    ("x = 5; x = a[i]; x = b[i]; 5 if x > 127", "x = 5; x = a.BYTES[i]; x = b.BYTES[i]; 5 if x > 127"),
    ("a[i] > 130; a[0..1] > 127; a[/b/] > 127; a[b, 1] > 127; a > 127; a[i] + 128; a[i] == ?b; x = a[i]", SAME),
    # a long text in pieces
    ("if a.size <= 12 then a[0, 12] end\na.slice(12, a.size - 12)",
     "if a.BYTES.size <= 12 then a.BYTES[0, 12] end\na.BYTES.slice(12, a.BYTES.size - 12)"),
    ("a.size > 12; b[0, 12]; a[0, 9]; a[1, 12]; c.size > 4; c[0, 4]; d.size > 3; d[0, 3]; e.size + 12; e[0, 12]", SAME),
    # one character: is it ASCII?
    ("a.scan(/./) { |b| c if b.size == 1 || $d.size == 1 || b.size == 4 || b.size > e; f = b; f.length > 1 }",
     "a.scan(/./) { |b| c if b.BYTES.size == 1 || $d.size == 1 || b.size == 4 || b.size > e; f = b; "
     "f.BYTES.length > 1 }"),
    ("a = b\nif a =~ /c/ && a.size < 2 then d end", "a = b\nif a =~ /c/ && a.BYTES.size < 2 then d end"),
    ("a { |b| c if b.size == 1 }", SAME),
    # \w was every character that isn't ASCII, too
    (r"a =~ /<(\w+)>/ || b =~ /[\w-]\\w/", r"a =~ /<([\w[^\x00-\x7f]]+)>/ || b =~ /[[\w[^\x00-\x7f]]-]\\w/"),
    ("a = /#{b}\\w\n \\w é\\w/x; ['\\w', :'\\w']",
     "a = /#{b}[\\w[^\\x00-\\x7f]]\n [\\w[^\\x00-\\x7f]] é[\\w[^\\x00-\\x7f]]/x; ['\\w', :'\\w']")]
ONLY_XP = [("@a = 1", "class Object;private;@a = 1\nend"), ("p @a", "class Object;private;p @a\nend"),
           ("def a() @a end\ndef b.a() @a end\nclass << a; @a = 1 end\nclass A; @a = 1 end", SAME)]
# There is no way to read these. The last one: which "next" is outside?
BROKEN = ["def broken(", "x = 'a", "case a\nwhen 1:", "# encoding: nonsense\nx = 1", "loop { next }; next\nplace (3, 4)"]
SHORT = {"PLACE { |new| ": "GameTransfer::OldRuby::Place.new { |game_transfer_value| ",
         " = new }": " = game_transfer_value }", "ONE(": "GameTransfer::OldRuby.one(", ".BYTES": ".game_transfer_bytes"}
MORE = "\nq, q.r = 1, 2", "\nq, PLACE { |new| q.r = new }.value = 1, 2"


def lengthened(text):
    for short, long in SHORT.items():
        text = text.replace(short, long)
    return text


START = r'''
require "json"
given = JSON.parse(File.read(ENV["GIVEN"]))
CFG = { "rgssVersion" => given["maker"], "gameTransfer" => { "for_mkxpz" => given["for_mkxpz"] } }
$RGSS_SCRIPTS, LOG, $VERBOSE = [], [], false
module System; def self.puts(line) LOG << line end end
module Kernel; def load_data(*) end end
ENV["OURS"].split(":").each { |file| load file }
Object.send(:remove_const, :Hangup) if defined?(Hangup)
given["games"].each do |texts|
  scripts = texts.map { |text| [1, "Boxes", "", text] }
  $RGSS_SCRIPTS = scripts if given["all"]
  GameTransfer::OldRuby.repair(scripts)
  puts({ "texts" => scripts.map(&:last), "old" => GameTransfer::OldRuby.old, "hangup" => !!defined?(Hangup),
         "log" => LOG.slice!(0..-1), "warnings" => $VERBOSE }.to_json)
end
'''
# Texts that JSON can't have, and what goes wrong
ODD = r'''
System, CFG, $RGSS_SCRIPTS, $VERBOSE = $stdout, { "rgssVersion" => 1 }, [], false
module Kernel; def load_data(*) end end
ENV["OURS"].split(":").each { |file| load file }
def repaired(*texts)
  scripts = texts.map { |text| [1, "Boxes", "", text && text.dup.force_encoding("UTF-8")] }
  GameTransfer::OldRuby.repair(scripts)
  puts scripts.map { |script| script[3].inspect }
end
repaired("if 1: 'caf\xE9' end", "# caf\xE9", "\uFEFF@@a = 1", 't.sub!(/a/) { "\x83[1]" }', nil)
$RGSS_SCRIPTS = [[1, "Boxes", "", "class A; @@a = 1 end"], [2, "Empty", "", nil]]
GameTransfer::OldRuby.repair($RGSS_SCRIPTS)
puts $RGSS_SCRIPTS[0][3]
$RGSS_SCRIPTS = []
def (GameTransfer::OldRuby).meaning(*) raise "something" end
repaired("class A; end", "if 1: 2 end")
GameTransfer::OldRuby.repair([nil])
'''
# What a map, the common events and the battles hold: lists of commands. 355 is a script, 655 one more line of it, 111 a
# condition (a script if it begins with 12), 209 a route for a figure, in which 45 is a script.
EVENTS = r'''
module RPG
  EventCommand, CommonEvent = Struct.new(:code, :parameters), Struct.new(:list)
  Event, Troop, Map = Struct.new(:pages), Struct.new(:pages), Struct.new(:events)
  Page, MoveRoute, MoveCommand = Struct.new(:list, :move_route), Struct.new(:list), Struct.new(:code, :parameters)
  BattlePage = Struct.new(:list)
end
Own = Struct.new(:list, :pages, :events)  # a class of the game that only looks like those
def commands
  route = RPG::MoveRoute.new([[45, ["place (3, 4)"]], [1, []], [44, ["place (3, 4)", 1]], [45, [nil]]]
                               .map { |step| RPG::MoveCommand.new(*step) })
  [[101, "when 1: they say"], [355, "case 2"], [655, "when 2: 'two' # caf\xE9"], [655, ""], [655, "end"],
   [355, "$x ? 1 : 2 # when 1: this is fine"], [355, "if 1: broken("], [355, "text = 'Look,"],
   [655, "when 1: a text'"], [355, "case 3\nwhen 3: 'three'\nend"], [355, nil], [0, nil],
   [355, "x = f (1) + 2; @a = 1"], [355, "x.y -= z rescue 1"], [111, 12, "f (1) + 2 == g (3)"],
   [111, 1, "if 1: 2 end"], [209, 0, route]].map do |code, *given|
    given = given.map { |value| value.is_a?(String) ? value.dup.force_encoding("UTF-8") : value }  # as the engine does
    RPG::EventCommand.new(code, given)
  end
end
def page() RPG::Page.new(commands, RPG::MoveRoute.new([RPG::MoveCommand.new(45, ["if 1: 2 end"])])) end
FILES = { "map" => RPG::Map.new({ 3 => RPG::Event.new([page, page]) }),
          "common" => [nil, RPG::CommonEvent.new(commands), RPG::CommonEvent.new(commands)],
          "battles" => [nil, RPG::Troop.new([RPG::BattlePage.new(commands), RPG::BattlePage.new(commands)])],
          "other" => { 1 => "when 1: x" }, "actors" => [nil, 7], "own list" => [Own.new([1, "a"], 5, 5)],
          "own events" => Own.new(5, 5, [1]), "no events" => RPG::Map.new(nil),
          "odd events" => RPG::Map.new({ 1 => nil, 2 => RPG::Event.new([RPG::Page.new([5])]) }) }
module Kernel
  def load_data(name) FILES[name] end
  module_function :load_data
end
CFG, System, $VERBOSE = { "rgssVersion" => ENV["MAKER"].to_i }, $stdout, false
$RGSS_SCRIPTS = [[1, "Main", "", ENV["MAIN"]]]
ENV["OURS"].split(":").each { |file| load file }
map, common, battles = load_data("map").events[3].pages, Kernel.load_data("common"), load_data("battles")[1].pages
def texts(list)
  list.flat_map { |command| command.parameters.empty? ? [nil] : command.parameters }
      .flat_map { |given| given.is_a?(RPG::MoveRoute) ? texts(given.list) : [given] }
end
lists = [*map, *common.compact, *battles].map { |place| texts(place.list) }
puts "#{lists.size} #{lists.uniq.size}", lists[0].map(&:inspect)
puts map.map { |page| page.move_route.list[0].parameters[0] }, "warnings #{$VERBOSE}"
puts FILES.keys.drop(3).map { |name| "#{name}: #{load_data(name).equal?(FILES[name])}" }
'''


@unittest.skipUnless(os.access(base.RUBY, os.X_OK), "this macOS has no Ruby of its own")
class TextTests(base.Games):
    ours = f"{base.part('compat')}:{base.part('oldruby')}"

    def repaired(self, maker, *games, **settings):
        given = self.temp / "given.json"
        given.write_text(json.dumps({"maker": maker, "games": games, **settings}))
        return [json.loads(line) for line in self.ruby(self.temp, START, GIVEN=str(given), OURS=self.ours)]

    def test_every_repair(self):
        # each one alone, and in front of something else that has to be changed: neither may keep the other from it
        more, there = map(lengthened, MORE)
        for maker, changed, left in ((1, WORDS + EVERYWHERE + ONLY_OLD + ONLY_XP, []),
                                     (2, WORDS + EVERYWHERE + ONLY_OLD, ONLY_XP), (3, EVERYWHERE, ONLY_OLD + ONLY_XP)):
            cases = [(before, before if after is SAME else lengthened(after)) for before, after in changed]
            cases += [(before, before) for before, _after in left]
            cases += [(before + more, after[:-4] + there + "\nend" if "class Object;" in after else after + there)
                      for before, after in cases]
            for (before, after), game in zip(cases, self.repaired(maker, *([before] for before, _after in cases))):
                self.assertEqual(game["texts"], [after], f"RGSS {maker}: {before}")
                self.assertEqual(len(game["log"]), before != after, before)
                self.assertIs(game["warnings"], False)
        for (before, _after), game in zip(WORDS, self.repaired(3, *([before] for before, _after in WORDS))):
            self.assertEqual(game["texts"], [before])
            self.assertIn("not readable by Ruby", game["log"][0])

    def test_windows_line_ends(self):
        cases = [(before, lengthened(after)) for before, after in WORDS + EVERYWHERE + ONLY_OLD
                 if after and "class Object;" not in after]
        found = self.repaired(2, *([before.replace("\n", "\r\n")] for before, _after in cases))
        for (_before, after), game in zip(cases, found):
            self.assertEqual(game["texts"], [after.replace("\n", "\r\n")])

    def test_what_nobody_can_read(self):
        """It stays as it is, and the log says so. Nothing that a game has may stop it here."""
        for text, game in zip(BROKEN, self.repaired(1, *([text] for text in BROKEN))):
            self.assertEqual(game["texts"], [text])
            self.assertRegex(game["log"][0], r"^\[game-transfer\] script Boxes: not readable by Ruby \d")
        [game] = self.repaired(1, ["place (3, 4)", BROKEN[0], "x = 1"])
        self.assertEqual(game["texts"], ["place(3, 4)", BROKEN[0], "x = 1"])
        self.assertRegex(game["log"][0], r"^\[game-transfer\] script Boxes: changed for Ruby \d")
        self.assertEqual(len(game["log"]), 2)
        lines = self.ruby(self.temp, ODD, OURS=self.ours)
        lines = [line for line in lines if not line.startswith("[game-transfer] script")]
        self.assertEqual(lines[:-1], [
            '"if 1 then \'caf\uFFFD\' end"', r'"# caf\xE9"', r'"class Object;private;@@a = 1\nend"',
            r'"t.sub!(/a/) { \"\\u{f0083}[1]\" }"', "nil", "GameTransfer::OldRuby.settle;class A; @@a = 1 end",
            '"class A; end"', '"if 1 then 2 end"'])
        self.assertRegex(lines[-1], r"^\[game-transfer\] the scripts couldn't be changed: NoMethodError: ")

    def test_games_with_a_newer_ruby(self):
        """Nothing changes its meaning when the game was made for another Ruby. But what can't be read is repaired."""
        proc, broken = "x = proc { |a| return a }", "place (3, 4)"
        for maker, sign, new in ((1, "f = ->(a) { a }", True), (1, "a&.b", True), (1, "f = '->' # a&.b", False),
                                 (2, "f = -> { 1 }", True), (2, "x = 5", False)):
            [game] = self.repaired(maker, [proc, sign, broken])
            self.assertEqual(game["old"], not new, sign)
            self.assertEqual(game["texts"], [proc if new else "x = proc { |a| lambda { return a }.call }", sign,
                                             "place(3, 4)"])
        self.assertEqual(self.repaired(1, [proc, broken], for_mkxpz=True)[0]["texts"], [proc, "place(3, 4)"])
        self.assertEqual(self.repaired(1, ["place (-> { 3 }, 4)"])[0]["texts"], ["place(-> { 3 }, 4)"])
        for sign, new in (("a&.b", True), ("f = ->(a) { a }", False)):  # VX Ace's Ruby had "->"
            [game] = self.repaired(3, [sign, "x.y -= 1 rescue nil"])
            self.assertEqual(game["texts"][1], "x.y -= 1 rescue nil" if new else "(x.y -= 1 ) rescue nil")

    def test_which_rpg_maker(self):
        """Scripts see it from Ruby's version. Those that know mkxp-z get its own."""
        asked = 'x = RUBY_VERSION == "{}" ? 1 : 2\ny = RUBY_VERSION[0..2] != "{}"\nputs RUBY_VERSION # é'
        case = 'case RUBY_VERSION\nwhen "1.8.1" then 1\nwhen "1.9.2" then 2\nend'
        for maker, mine, other in ((1, "1.8.1", "1.9.2"), (2, "1.8.1", "1.9.2"), (3, "1.9.2", "1.8.1")):
            told = asked.format(mine, mine[:3])
            want = told.replace("RUBY_VERSION == ", f'"{mine}" == ').replace("RUBY_VERSION[", f'"{mine}"[')
            for more, known in (
                    ("", False), ("# only MKXP here", False), ("x = 'System.is_mac? '", False),
                    ("Mine.platform; System.exit", False), ("y = defined?(MKXP)", True), ("$mkxp = 1", True),
                    ("z = System.is_mac?", True), ("z = System::VERSION", True)):
                [game] = self.repaired(maker, [told, case, more])
                self.assertEqual(game["texts"][:2], [told, case] if known else
                                 [want, case.replace("RUBY_VERSION", f'"{mine}"')], more)
                self.assertEqual(game["hangup"], maker == 1 and not known)
            for version in ("3.1.3", other):
                same = [asked.format(version, version[:3])]
                self.assertEqual(self.repaired(maker, same)[0]["texts"], same)

    def test_a_class_with_another_parent(self):
        first, second = "class A < B; end", "module M; class A < C; def a() end end end\nclass A < C; end"
        above = "GameTransfer::OldRuby.above(self, :A, {})"
        cases = [([first, second], [first.replace("B", above.format("B")), second.replace("C", above.format("C"))]),
                 ([first, first, "class A; end"], SAME), (["class A; end", "class A < Object; end"], SAME),
                 (["class A; end", first], ["class A; end", first.replace("B", above.format("B"))]),
                 (["class String < Object; end\nclass Array < B; end"], [
                     "class String < Object; end\nclass Array < GameTransfer::OldRuby.above(self, :Array, B); end"])]
        for (before, after), game in zip(cases, self.repaired(2, *(before for before, _after in cases))):
            self.assertEqual(game["texts"], after or before)
        self.assertEqual(self.repaired(3, [first, second])[0]["texts"], [first, second])

    def test_marks_are_the_same_in_all_scripts(self):
        gives, asks = 't.gsub!(/a/) { "\\x83[1]" + "\\x90[1]" }', 'case c\nwhen "\\203"\n1\nend'
        self.assertEqual(self.repaired(1, [gives, asks])[0]["texts"], [
            gives.replace("\\x83", "\\u{f0083}"), asks.replace("\\203", "\\u{f0083}")])
        self.assertEqual(self.repaired(3, [gives, asks])[0]["texts"], [gives, asks])

    def test_what_begins_the_last_script(self):
        settle, own, last = "GameTransfer::OldRuby.settle;", "class A; @@a = 1 end", "x = 1 # é"
        cases = [([own, last, "# @@a", " \n"], [own, settle + last, "# @@a", " \n"]),
                 ([last, "# @@a"], [settle + last, "# @@a"]),
                 ([own, "rgss_main { 1 }", last], [own, settle + "rgss_main { 1 }", settle + last]),
                 ([own, "if a\n$scene.main\nend", last], [own, settle + "if a\n$scene.main\nend", settle + last]),
                 ([own, "$scene.main", "# @@a"], [own, settle + "$scene.main", settle + "# @@a"][:2] + ["# @@a"]),
                 (["class A; def getc() 1 end end", last], ["class A; def getc() 1 end end", settle + last]),
                 (["def a.snap_to_bitmap() 1 end\n" + last], [settle + "def a.snap_to_bitmap() 1 end\n" + last]),
                 ([own, "# encoding: utf-8\n" + last], [own, "# encoding: utf-8\n" + settle + last]),
                 ([own, "=begin\n=end\n" + last], [own, settle + "\n=begin\n=end\n" + last]),
                 ([own, BROKEN[0]], SAME), (["# @@a"], SAME), (["class A; def get() 1 end end", last], SAME)]
        for (before, after), game in zip(cases, self.repaired(2, *(before for before, _after in cases), all=True)):
            self.assertEqual(game["texts"], after or before)
            self.assertEqual(len(game["log"]), BROKEN[0] in before)

    def test_events(self):
        """Ruby reads the scripts in events only when they happen: an error in one would stop a game in the middle."""
        repaired = [
            "\"when 2 then 'two' # caf\ufffd\"", r'''"case 3\nwhen 3 then 'three'\nend"''', '"x = f(1) + 2; @a = 1"',
            '"(x.y -= z ) rescue 1"', '"f (1) + 2 == g(3)"', '"place(3, 4)"', "if 1 then 2 end"]
        left = [r'''"when 2: 'two' # caf\xE9"''', r'''"case 3\nwhen 3: 'three'\nend"''', '"x = f (1) + 2; @a = 1"',
                '"x.y -= z rescue 1"', '"f (1) + 2 == g (3)"', '"place (3, 4)"', "if 1: 2 end"]
        for maker, main, (two, three, sums, rescued, condition, step, route) in (
                (1, "x = 1", repaired), (3, "x = 1", left),
                (2, "a&.b", repaired[:2] + left[2:4] + repaired[4:])):  # a new Ruby: only what can't be read
            lines = self.ruby(self.temp, EVENTS, MAKER=str(maker), MAIN=main, OURS=self.ours)
            self.assertEqual(lines, [
                "6 1", '"when 1: they say"', '"case 2"', two, '""', '"end"', '"$x ? 1 : 2 # when 1: this is fine"',
                '"if 1: broken("', '"text = \'Look,"', '"when 1: a text\'"', three, "nil", "nil", sums, rescued, "12",
                condition, "1", '"if 1: 2 end"', "0", step, "nil", '"place (3, 4)"', "1", "nil", route, route,
                "warnings false", "other: true", "actors: true", "own list: true", "own events: true",
                "no events: true", "odd events: true"])


# ---- small games in the real engine ----------------------------------------------------------------------------------
# Each script needs a repair, and check compares what the Ruby of the time gave: 1.8.1 and 1.9.2 themselves were asked.
FOR_ALL = {
    "Which maker": r'''
RGSS = case RUBY_VERSION
       when "1.8.1" then defined?(Hangup) ? 1 : 2
       when "1.9.2" then 3
       end''',
    "Walls": r'''
class Wall
  attr_reader :wide, :high
  def initialize(*sizes) @wide, @high = sizes end
  def name
    return "small" if wide < 5
  else
    return "large"
  end
end
$wall = Wall.new(4, 5)''',
    "Lamps": r'''
Lamp = Struct.new(:power, :next)
def lamp
  one, one.power = Lamp.new, 40
  one
end
def dimmed(light)
  light.power -= 10 rescue nil
  light ? light.power : "no lamp"
end''',
    "Loaded": r'''
@@loaded = ["Walls"]
def loaded?(name) @@loaded.include?(name) end
class << Input
  @@calls = 7
  def calls; @@calls end
end''',
    "Skills": '''
class Thing; end
class Skill < Thing
  @@mask = "?"
  def hidden; @@mask * 3 end
end''',
    "Things": 'class Thing; @@mask = "-" end',
    "Menus": r'''
class Menu
  def method_missing(name, *given) name == :select ? [name, *given] : super end
  def draw(value) send("draw_#{value.class}", value) end
  def draw_Fixnum(value) "number #{value}" end
end'''}
ONLY_FOR_OLD = {
    "Doors": r'''
class Wall
  def inside? (x, y)
    x.between? (0, wide) &&
    y.between? (0, high)
  end
  def side(number)
    next if number > 3
    case number
    when 0: "left"
    when 1: "right"
    end
  end
end
$door = Wall.new (2, 3)''',
    "Patterns": r'''
CONTROL, FOREIGN, MARKED = /[\x00-\x1f\x7f-\x9f]/, /[\x80-\xff]/, /[\x80-\xff]\[\d\]/''',
    "Rooms": r'''
def double(n) n * 2 end
$sums = [(x = double (5) + 100), (if double (5) < 50 then "small" end)]
$pair = double (3), 7
def first_of(*wanted)
  list = *wanted[0]
  word = *wanted[1]
  list.index(word)
end
def only_one() return *[7] end
def many(*all) $many = all.size end
many ()''',
    "Actions": r'''
ACTIONS = { "open" => proc { |key|
              if key.nil?
                return "locked"
              end
              next "open"
            }, "look" => proc do return "dark" end }
def walk
  action = proc { |x| return x * 2 }
  [1, 2].map { |x| action.call(x) } + ["there"]
end''',
    "Panels": r'''
class Panel; def look() "panel" end end
class Listing < Panel; def index() 3 end end
class Page < Panel; def turn() 1 end end
module Shop; class Page < Panel; end end''',
    "Panels again": r'''
class Page < Listing; def shown() [look, index, respond_to?(:turn)] end end
class Page < Listing; def more() shown end end
module Shop; class Page < Listing; end end
class Plane < Sprite; end''',
    "Talk": r'''
class Talk
  def initialize(text) @text = text.clone end
  def parts
    @text.gsub!(/\\C\[([0-9]+)\]/i) { "\x83[#{$1}]" }
    @text.gsub!(/\\B/i) { "\204" }
    found = []
    while (letter = @text.slice!(/./m))
      case letter
      when "\x83"
        @text.sub!(/\[([0-9]+)\]/, "")
        found << $1.to_i
      when "\204" then found << :bold
      else found << letter
      end
    end
    found
  end
  def self.without_marks(text) text.gsub(/\\C/) { "\x83" }.gsub(MARKED, "") end
end''',
    "Chests": r'''
class Chest
  def initialize(name) @name = name end
  def wooden?() @name[0, 3] == "木" end
  def number() @name[0, 6] == "木箱" && @name.size > 6 ? @name[6, @name.length - 6].to_i : 0 end
end
module Words
  def self.letters(text)
    list, place = [], 0
    while place < text.size
      first = text[place]
      size = first == ?\\ ? 2 : first < 128 ? 1 : 3
      list << text[place, size]
      place += size
    end
    list
  end
  def self.width(text)
    width = 0
    text.scan(/./) { |letter| width += letter.size == 1 ? 8 : 16 }
    width
  end
  def self.pages(text) text.size <= 12 ? [text] : [text[0, 12], text.slice(12, text.size - 12)] end
  def self.bytes(text) text[0] > 127 ? [text[1], text[1, 1][/a/], text[-1], text[50], text[3..-1], text[/b/]] : [] end
  def self.lists(one) [one[0] < 128, one[0, 3] == "木", one.size, "a b" =~ / /] end
end''',
    "Fonts": r'''
unless Font.exist?("Paper Gothic")
  print "Please install the font Paper Gothic."
  exit
end
exit if not Font.exist? "Paper Mincho"
$fonts = ["Paper Gothic", "Paper Mincho", "Paper Sans"].map { |name| Font.exist?(name) }''',
    "Packages": r'''
class Package
  def initialize(text) @text, @at = text, -1 end
  def getc; @text[@at += 1] end
  def read(size) part = @text[@at + 1, size]; @at += size; part end
end
class Letters  # its getc has always given texts
  def initialize(text) @text = text.clone end
  def getc; @text.slice!(/./m) end
end
class Newer  # knows both Rubys
  def getc; "x" end
  def getbyte; 5 end
  def read(size) "x" * size end
end''',
    "Helpers": r'''
def using(window) yield; window << "closed" end
module Shop; def self.open(window) using(window) { window << "open" }; window end end'''}
ONLY_FOR_ACE = {
    "Commas": r'''
def list(*all) all end
$list = [1, 2].map { |one| list one, 3,
}'''}
ONLY_FOR_XP = {
    "Speed": '@speed = 5\n$speed = proc { @speed }',
    "Screen": '''
module Graphics
  def self.snap_to_bitmap
    done = Win32API.new("system/Screenshot", "Shot", "p", "l").call("x")
    done == 0 ? nil : done
  end
end'''}
CHECKS = r'''
def check(name, want)
  got = begin; yield; rescue Exception => error; "#{error.class}: #{error.message}"; end
  got == want ? $right = $right.to_i + 1 : $stderr.puts("NOT OK #{name}: #{got.inspect}")
end
check("which maker", CFG["rgssVersion"]) { RGSS }
check("an else that did nothing", ["small", "large"]) { [$wall.name, Wall.new(6, 5).name] }
check("a new lamp", 40) { lamp.power }
check("rescue", ["no lamp", 30]) { [dimmed(nil), dimmed(lamp)] }
check("variables outside of classes", [true, false, 7]) { [loaded?("Walls"), loaded?("x"), Input.calls] }
check("a variable that the parent has, too", 3) { Skill.new.hidden.size }
check("private functions", [[:select, 5], [:select, [5]], false, [2], nil, [["RGSS"], [], []]]) do
  file = File.open("Game.ini")
  [Menu.new.select(5), Menu.new.select([5]), Menu.new.respond_to?(:select), [1, 2].select { |x| x > 1 },
   select(nil, nil, nil, 0), select([file]).map { |list| list.map { |one| one.read[/RGSS/] } }]
end
check("the class of a number", ["number 5", true]) { [Menu.new.draw(5), 5.class == Fixnum] }
check("a single %", ["5%", "5%", "a 7%", "5%", 2]) do
  wrong = [proc { sprintf("%d") }, proc { "%d %d" % [1] }].select do |code|
    begin; code.call; false; rescue ArgumentError; true; end
  end
  [sprintf("%d%", 5), "%d%" % 5, format("%s %d%", "a", 7), Kernel.format("%d%", 5), wrong.size]
end
check("texts that change", "!") { nil.to_s << "!" }
'''
CHECKS_FOR_OLD = r'''
check("brackets", [2, 3, true, false]) { [$door.wide, $door.high, $door.inside?(1, 3), $door.inside?(1, 4)] }
check("colons", ["left", "right", "LocalJumpError"]) do
  [$door.side(0), $door.side(1), ($door.side(4) rescue $!.class.to_s)]
end
check("bytes in patterns", ["a.b", 3, nil]) { ["a\tb".gsub(CONTROL, "."), "caf\303\251" =~ FOREIGN, "cafe" =~ FOREIGN] }
check("a space before brackets", [[110, "small"], [6, 7]]) { [$sums, $pair] }
check("nothing in the brackets", 0) { $many }
check("lists with one thing", [1, 7]) { [first_of(["a", "b"], "b"), only_one] }
check("return in a proc", ["locked", "open", "dark", [2, 4, "there"]]) do
  [ACTIONS["open"].call(nil), ACTIONS["open"].call(1), ACTIONS["look"].call, walk]
end
check("a class with another parent", [["panel", 3, false], 3, true]) do
  [Page.new.more, Shop::Page.new.index, Plane.superclass == Sprite]
end
check("marks in a text", [["é", 3, "b", :bold], "é[6]"]) do
  [Talk.new('é\C[3]b\B').parts, Talk.without_marks('\C[5]é[6]')]
end
check("numbers from a text", [65, [5, "é", 300], "A", "x", 5]) do
  [Package.new("A").getc, Marshal.load(Package.new(Marshal.dump([5, "é", 300]))), Letters.new("A").getc,
   Newer.new.getc, Newer.new.getbyte]
end
check("a function named using", [["open", "closed"], ["closed"]]) { [Shop.open([]), (using(list = []) {}; list)] }
check("old functions", [2, true, "a1", "[\"a\", 1]", "[...]", 2, true, false]) do
  Thread.critical = true
  round = []
  round << round
  [[1, nil, 2].nitems, Thread.critical, ["a", 1].to_s, ["a", 1].inspect, round.to_s[/\[\.+\]/], "c"[0] - 97,
   "abc".include?(98), "abc".include?(5)]
end
check("the size of a text", [40, 2, 64, [9, 10], 4]) do
  text = "漢字ab"
  [text.size * 5, "漢字".size / 3, [text.length, 3].max * 8, [[1, 2, 3].size * 3, [1, 2].length * 5],
   text.scan(/./).size]
end
check("texts in bytes", [[true, false, false, false], [12, 0, 0, 0]]) do
  chests = ["木箱12", "石箱3", "", "箱木"].map { |name| Chest.new(name) }
  [chests.map { |chest| chest.wooden? }, chests.map { |chest| chest.number }]
end
check("letters", [["a", "\\C", "木", "b", "箱"], 40, [["石の木箱"], ["石の木箱", "ab"], ["ab"]]]) do
  [Words.letters("a\\C木b箱"), Words.width("a木箱"), ["石の木箱", "石の木箱ab", "ab"].map { |text| Words.pages(text) }]
end
check("single bytes", [[156, nil, 98, nil, "ab", "b"], []]) { [Words.bytes("木ab"), Words.bytes("ab")] }
check("lists that look like texts", [true, false, 4, 1]) { Words.lists([5, 6, 7, 8]) }
check("Chinese characters in a pattern", ["漢字", nil, "a_1"]) do
  ["<漢字>"[/<(\w+)>/, 1], "< >"[/<(\w+)>/, 1], "-a_1-"[/\w+/]]
end
check("fractions in a text", ["3.3", "0.333333333333333", "-2.5", "[0.3]", "3", "3.0"]) do
  [(1.1 * 3).to_s, "#{1.0 / 3}", -2.5.to_s, [0.1 * 3].inspect, (0.1 * 3 * 10).to_s, 3.0.to_s]
end
check("a list with it, a list of lines", [[5], ["a\n", "b"], ["b"]]) do
  [5.to_a, "a\nb".to_a, "a\nb".select { |line| line =~ /b/ }]
end
check("fonts without which a game ends", [true, true, false]) { $fonts }
check("no DL", nil) { defined?(DL) }
check("a script in an event", 11) do
  event, lines = RPG::CommonEvent.new, ["case 2", "when 2: $sum = 3", "end; x = double (3) + $sum + 2"]
  event.list = lines.map { |line| RPG::EventCommand.new(655, 0, [line]) }
  event.list[0].code = 355
  save_data([nil, event], "Events.dat")
  eval(load_data("Events.dat")[1].list.map { |command| command.parameters[0] + "\n" }.join)
end
'''
CHECKS_FOR_XP = r'''
check("variables outside of classes, in XP", 5) { $speed.call }
check("a picture of the screen", [Bitmap, 640]) { [Graphics.snap_to_bitmap.class, Graphics.snap_to_bitmap.width] }
'''
CHECKS_FOR_ACE = r'''
check("a comma before the end", [[1, 3], [2, 3]]) { $list }
check("the parent's variable", "---") { Skill.new.hidden }
check("nothing has no number", [0, 3]) { [(nil.id rescue 0), Struct.new(:id).new(3).id] }
check("what only XP and VX had", [10, nil, "3.3000000000000003", "NoMethodError"]) do
  ["漢字".size * 5, "<漢字>"[/<(\w+)>/, 1], (1.1 * 3).to_s, (5.to_a rescue $!.class.to_s)]
end
check("a place for bytes", [0, "\0" * 4, -1]) do
  place = DL::CPtr.new(DL.malloc(256), 256)
  Win32API.new("user32", "GetKeyboardState", "p", "i").call(place.to_i)
  place[7] = 255
  [place[1], place[0, 4], place[7]]
end
check("the rest of DL", "NameError") { DL::CPtr.new(5) rescue $!.class.to_s }
check("a new map", [20, 15, "", ""]) do
  map = RPG::Map.new(20, 15)
  [map.width, map.height, map.battleback1_name, map.battleback2_name]
end
'''
# With F12 a player starts again: all scripts once more, in the same Ruby
AGAIN = """
$stderr.puts "#{$right} right"
exit if $again
$again = true
raise RGSS == 3 ? RGSSReset : Reset"""
# The first script starts all the others, against XP's "script is hanging"
LOADER = r'''
callcc { |$back| }
for number in 1...$RGSS_SCRIPTS.size
  eval(Zlib::Inflate.inflate($RGSS_SCRIPTS[number][2]))
end
$sizes = ["$one = '\u00e9'.size", "$two = '\xE9\x05'.size"].map do |code|  # the second one isn't UTF-8
  packed = Zlib::Deflate.deflate(code)
  eval(Zlib::Inflate.inflate(packed))
end
$stderr.puts "#{$right} right", "sizes #{$sizes.inspect}"
exit'''


@unittest.skipUnless(base.RUNTIMES, "GAMETRANSFER_TEST_RUNTIMES names no cache")
class OldGameTests(base.Engine):
    def played(self, version, name, codes):
        folder = self.game(version, name, base.ini(version, name), **codes)
        with mock.patch.object(rgss, "run", self.unseen):
            code, lines, _seconds = run.play(folder, limit=30, saves_to=self.temp / "saves")
        self.assertEqual(code, 0, lines)
        return [line.strip() for line in lines]

    def good(self, lines, checks, times=1):
        self.assertEqual([line for line in lines if re.match("NOT OK|.*couldn't be changed", line)], [])
        self.assertIn(f"{checks.count(chr(10) + 'check(') * times} right", lines, "\n".join(lines))

    def test_games_of_every_rpg_maker(self):
        for version, codes, checks in (
                (1, {**FOR_ALL, **ONLY_FOR_OLD, **ONLY_FOR_XP}, CHECKS + CHECKS_FOR_OLD + CHECKS_FOR_XP),
                (2, {**FOR_ALL, **ONLY_FOR_OLD}, CHECKS + CHECKS_FOR_OLD),
                (3, {**FOR_ALL, **ONLY_FOR_ACE}, CHECKS + CHECKS_FOR_ACE)):
            lines = self.played(version, f"Old game {version}", {**codes, "Main": checks + AGAIN})
            self.good(lines, checks, times=2)
            changed = {line.split("script ")[1].split(":")[0] for line in lines if "changed for Ruby" in line}
            self.assertEqual(changed, {
                1: {"Which maker", "Walls", "Lamps", "Loaded", "Main", *ONLY_FOR_OLD, *ONLY_FOR_XP}
                   - {"Fonts", "Packages", "Helpers", "Screen"},
                2: {"Which maker", "Walls", "Lamps", "Loaded", "Main", *ONLY_FOR_OLD}
                   - {"Fonts", "Packages", "Helpers"},
                3: {"Which maker", "Walls", "Lamps", "Loaded", "Commas"}}[version])

    def test_a_script_that_starts_the_others(self):
        lines = self.played(1, "Loader", {"Loader": LOADER, **FOR_ALL, **ONLY_FOR_OLD, "Main": CHECKS + CHECKS_FOR_OLD})
        self.good(lines, CHECKS + CHECKS_FOR_OLD)
        self.assertIn("sizes [1, 2]", lines)

    def test_a_game_for_a_newer_ruby(self):
        lines = self.played(1, "New", {"New": "TWICE = ->(x) { x * 2 }", "Main": r"""
$stderr.puts "now: " + [["a", 1].to_s, TWICE.(4), RUBY_VERSION, ("c" - 97 rescue "no numbers"), 5.class,
                        Module.private_method_defined?(:using)].join("; ")
exit"""})
        self.assertIn('now: ["a", 1]; 8; 3.1.3; no numbers; Integer; true', lines)


if __name__ == "__main__":
    unittest.main()
