# encoding: utf-8
# Game Transfer: what games expect that were written for an old Ruby. RPG Maker XP and VX came with Ruby 1.8.1, VX Ace
# with 1.9.2, mkxp-z has 3.1. Some scripts can't be read any more, and one of those stops the whole game. Others can be
# read but mean something else, or call functions that are gone.
#
# mkxp-z has unpacked the game's scripts into $RGSS_SCRIPTS: [number, name, packed, text]. The texts are changed there,
# in memory, only in the places that need it and only if Ruby can read the result. The log names those scripts.
require "ripper"

module GameTransfer
  module OldRuby
    # The words that Ruby 1.8 also let a colon follow, and what has to stand there today.
    COLON = { "when" => " then", "if" => " then", "elsif" => " then", "unless" => " then", "rescue" => " then",
              "while" => " do", "until" => " do", "for" => " do" }.freeze
    NEST = { :on_lparen => 1, :on_lbracket => 1, :on_lbrace => 1, :on_embexpr_beg => 1, :on_tlambeg => 1,
             :on_rparen => -1, :on_rbracket => -1, :on_rbrace => -1, :on_embexpr_end => -1 }.freeze
    BLANK = %i[on_sp on_nl on_ignored_nl on_comment on_embdoc_beg on_embdoc on_embdoc_end].freeze
    GOES_ON = Ripper::EXPR_BEG | Ripper::EXPR_FNAME | Ripper::EXPR_DOT | Ripper::EXPR_CLASS  # behind "+", "else", "."
    TEXTS = [:on_tstring_content, :on_comment, :on_embdoc].freeze

    NODE = RubyVM::AbstractSyntaxTree::Node
    SETS = %i[LASGN DASGN DASGN_CURR IASGN GASGN CVASGN CDECL].freeze
    CALLS = { :FCALL => 1, :CALL => 2, :SUPER => 0, :YIELD => 0, :DEFINED => 0 }.freeze  # where what they get is
    LOOSE = %i[CVAR CVASGN IVAR IASGN].freeze  # @@x and @x: read, set

    # What to look at in a script, by the kind of its parts: in games of all three RPG Makers, and only in old ones.
    ALWAYS = { :MASGN => [:look_up_later], :OP_ASGN1 => [:rescue_all], :OP_ASGN2 => [:rescue_all] }.freeze
    OLD = { :ATTRASGN => [:take_one], :SPLAT => [:return_one], :ITER => [:return_from_proc], :CLASS => [:new_parent],
            :OPCALL => [:count_bytes], :LIT => [:all_letters], :DREGX => [:all_letters] }
          .merge(SETS.map { |kind| [kind, [:take_one, :rescue_all]] }.to_h)
          .merge(CALLS.map { |kind, _| [kind, [:close_up]] }.to_h, ALWAYS).freeze

    # Only the scripts of VX Ace with one of these can have something for them.
    SIGNS = /@@|,[ \t]*[@$]{0,2}\w+(?:\.\w+|\[[^\]\n]*\])+[ \t]*(?:,[^=\n]*)?=(?![=~>])|[-+*\/%|&^<>]=[^\n]*\brescue\b/n

    # Bytes that are no characters, at the beginning of a text, and where they are looked for or come from: see "marked"
    MARK = /"\\(?:x[89abAB]\h|2[0-7]{2})/n
    ASKED = /(?:\bwhen\b|[=!]=)[^\n]*/n
    GIVEN = /\bg?sub!?\b[^\n]*?(#{MARK})(?=["\[#])/n

    COUNTING = [*SETS, :CALL, :OPCALL, :LIT].map { |kind| [kind, true] }.to_h.freeze  # see counts?
    PIECES = %i[[] slice size length].freeze
    COMPARED = %i[== != < > <= >=].freeze
    EDGES = [127, 128, 191, 192, 223, 224, 239, 240].freeze  # what tells the bytes of a character apart

    KIND = /^[ \t]*class[ \t]+([A-Z]\w*)(?:[ \t]*<[ \t]*((?:::)?[A-Z]\w*(?:::[A-Z]\w*)*))?/n

    class << self
      attr_reader :old  # a game for Ruby 1.8, which isn't made for mkxp-z or another newer Ruby

      # ---- 1. Scripts that can't be read ----

      # What Ruby says about a script that it can't read, or nil.
      def complaint(code)
        RubyVM::InstructionSequence.compile(code)
        nil
      rescue SyntaxError => error
        error.message.scrub
      rescue ArgumentError => error  # the first line names an unknown encoding
        ":1: #{error.message}"
      end

      # The script as today's Ruby can read it: the same one if it can, nil if there is no way.
      def readable(code)
        return code unless complaint(code)
        # name (*list): "(*" can't be anything else. So also in the texts that a script gives to eval.
        code = code.b.gsub(/(?<=[\w?!])[ \t]+(?=\([*&][a-z_@$])/n, "").force_encoding(code.encoding) if MAKER < 3
        # All at once first. Behind an error Ruby may take a text for code. If it did: one by one, which takes longer.
        all = repaired(code, true)
        all && texts_kept?(code.scrub, all) ? all : repaired(code, false)
      rescue StandardError
        nil
      end

      def repaired(code, all)
        words = false
        while (complaint = complaint(code))
          number = complaint[/:(\d+): /, 1].to_i
          changed = code.scrub  # Ruby 1.8 didn't mind characters in another encoding
          changed = line_changed(code, number, complaint) if changed == code
          if changed == code && MAKER < 3  # VX Ace's own Ruby couldn't read those words either
            words = true
            changed = words_changed(code, all ? nil : number)
          end
          return if changed == code
          code = changed
        end
        last = words ? words_changed(code) : code  # nothing hides the words any more
        complaint(last) ? code : last
      end

      def texts_kept?(old, new)
        lines = old.b.lines
        tokens(new).all? do |(row, _), kind, text|
          !TEXTS.include?(kind) || lines[row - 1, text.b.count("\n") + 1].to_a.join.include?(text.b)
        end
      end

      # Ruby's own list of the words in a script. Behind some errors its "token" reads past the end of a line, which can
      # crash the engine. Only the list of errors needs it, and nobody asks for that one.
      def tokens(code)
        lexer = Ripper::Lexer.new(code)
        def lexer.token() "" end
        lexer.lex
      end

      # Some complaints say what is wrong with which line. Only the first one counts: the others may come from it.
      def line_changed(code, number, complaint)
        lines = code.lines
        line = lines[number - 1] or return code
        case complaint[/:\d+: (.+)/, 1]
        when /\Aelse without rescue/  # Ruby only warned, and ran what is before "else" and what is behind it
          only(line, "else", ";")
        when /\AInvalid (next|break|redo|retry)/  # outside of a loop: an error only when the game got there
          only(line, $1, "GameTransfer::OldRuby.outside")
        when /\Aformal argument cannot be a global variable/  # a place to come back to, which there isn't any more
          line.sub!(/\bcallcc\s*\{\s*\|\$\w+\|\s*\}/, "nil")
        when /\Asyntax error, unexpected/  # name a, b, and then the end: in VX Ace the last comma did nothing
          last = lines.first(number - 1).rindex { |before| before =~ /\A[ \t]*[^\s#]/ }
          ended = line =~ /\A[ \t]*(?:\}|(?:end|else|elsif|when|rescue|ensure)\b)/
          lines[last].sub!(/,(?=[ \t]*(?:#[^"'\n]*)?\r?$)/, "") if last && ended
        when /\Ainvalid multibyte escape/  # /[\x80-\xff]/: bytes, which are no characters in UTF-8
          line.gsub!(/(?<!\\)\\([23][0-7]{2})/) { format("\\x%x", $1.oct) }  # the same as /[\200-\377]/
          line.gsub!(/(?<!\\)(?:(\\x\h\h|[^\\])-)?\\x([89a-f]\h)(?=([^\]]*\]\\\[)?)/i) do
            bytes($1, $2, $3 && $` !~ /\[\^[^\]]*\z/)
          end
        end
        lines.join
      end

      # Ruby 1.8 compared a range of bytes with the first byte of a character: up to \xff it had every character in it
      # that isn't ASCII, up to \xbf only marks (see "marks"). Before a "[" it was only marks, too, because the second
      # byte of a character isn't "[".
      def bytes(first, last, bracket)
        return "\\u{f00#{last}}" unless first
        ascii, from = first =~ /x([89a-f]\h)/i ? ["", $1] : ["#{first}-\\x7f", "80"]
        letters = "\\u0080-\\u{effff}" if last.hex >= 0xc2 && !bracket
        "#{ascii}\\u{f00#{from}}-\\u{f00#{last}}#{letters}"
      end

      # Changes a word if it is in the line only once: otherwise nobody knows which one is meant.
      def only(line, word, instead)
        line.sub!(/\b#{word}\b/, instead) if line.scan(/\b#{word}\b/).size == 1
      end

      def outside(*)
        raise LocalJumpError, "next, break, redo or retry outside of a loop"
      end

      # "when 1:" was "when 1 then", "while x:" was "while x do", and "name (1, 2)" was "name(1, 2)".
      # last: the line with the first error. Only what is before it is certain, and the first change in it.
      def words_changed(code, last = nil)
        lines, edits = code.b.lines, []
        parts = tokens(last ? code.lines.first(last).join : code)
        word, depth, choices = nil, 0, 0
        parts.each_with_index do |((row, column), kind, text, state), i|
          depth += NEST[kind].to_i
          if kind == :on_kw && COLON[text] && (word.nil? || depth == 0) && parts[i - 1][1] != :on_symbeg
            word, depth, choices = text, 0, 0
          elsif kind == :on_nl || kind == :on_semicolon || (kind == :on_kw && %w[then do].include?(text)) ||
                (kind == :on_comment && (state.to_i & Ripper::EXPR_BEG) == 0)  # it has the end of the line in it
            word = nil if depth <= 0
          elsif word && depth == 0 && [:on_op, :on_label, :on_label_end].include?(kind)  # also a: and "a":
            choices += 1 if text == "?"
            next unless text.end_with?(":") && text != "::"
            next choices -= 1 if choices > 0
            column += text.bytesize - 1
            blank = text == ":" ? parts[i - 1][2][/\A[ \t]+\z/].to_s.size : 0
            edits << [row, column - blank, blank + 1, COLON[word] + (lines[row - 1][column + 1] =~ /\s/ ? "" : " ")]
            word = nil
          elsif kind == :on_lparen && spaced_call?(parts, i)
            edits << [row, column - parts[i - 1][2].size, parts[i - 1][2].size, ""]
          end
        end
        edits.pop while last && edits.size > 1 && edits[-2][0] == last
        edits.reverse_each { |row, column, size, text| lines[row - 1][column, size] = text }
        lines.join.force_encoding(code.encoding)
      end

      # Ruby 1.8 took "x = name (1) + 2" for name(1) + 2. Only at the beginning of a statement "name (1) + 2" was
      # name((1) + 2), as it is today, but not with two values, none, "*list" or "a => b" in the brackets.
      def spaced_call?(parts, i)
        return false if i < 2 || parts[i - 1][2] =~ /[^ \t]/  # not a space
        _, kind, name, state = parts[i - 2]
        return %w[super yield defined?].include?(name) if kind == :on_kw
        call = [:on_ident, :on_const].include?(kind) && (state.to_i & (Ripper::EXPR_ARG | Ripper::EXPR_CMDARG)) != 0
        return false unless call  # a variable, or the name behind "def"
        return true unless begins?(parts, i - 2)
        depth = 0
        inside = parts.drop(i).take_while { |part| (depth += NEST[part[1]].to_i) > 0 }.drop(1)
        depth, first = 0, inside.find { |part| ![:on_sp, :on_ignored_nl].include?(part[1]) }
        first.nil? || %w[* &].include?(first[2]) ||
          inside.any? { |part| (depth += NEST[part[1]].to_i) == 0 && %w[, =>].include?(part[2]) }
      end

      # Does a statement begin with this word? For Ruby 1.8 one began behind a new line, ";" and "(", but not behind
      # "else", "do", "{ |x|" or "def name(a)", not even in the next line. (Ripper has on_nl for a new line that counts,
      # but behind an error that isn't sure.)
      def begins?(parts, i)
        last = (i - 1).downto(0).find { |k| !BLANK.include?(parts[k][1]) }
        return true if last.nil? || %i[on_semicolon on_lparen on_heredoc_end].include?(parts[last][1])
        return false if (parts[last][3].to_i & GOES_ON) != 0 && parts[last][1] != :on_regexp_end
        return false unless parts[last + 1...i].any? { |_, kind, text| kind != :on_sp && text.include?("\n") }
        return true unless parts[last][1] == :on_rparen
        depth = 0
        first = last.downto(0).find { |k| (depth -= NEST[parts[k][1]].to_i) == 0 }.to_i
        parts[[first - 6, 0].max...first].map { |part| part[2] }.join !~ /\bdef[ \t]+\S+[ \t]*\z/
      end

      # ---- 2. Scripts that mean something else ----

      # The script with the meaning that it had, the same one if that hasn't changed. Ruby's own reading of it says
      # where to change something, so texts and comments stay as they are.
      # inside: it runs in an object, as those of events do.
      def meaning(code, inside = false)
        return code unless @old || code.b =~ SIGNS
        tree = RubyVM::AbstractSyntaxTree.parse(code)
        changes, rules = Changes.new(code), @old ? OLD : ALWAYS
        counting = []  # for each function, what look_at_bytes needs of it
        each_part(tree) do |part, kind, inner, function|
          if COUNTING[kind] && @old && counts?(kind, inner)
            counting << function if function.empty?
            function << part
          end
          rules[kind]&.each { |rule| send(rule, part, changes) } || true
        end
        counting.each { |parts| look_at_bytes(parts, changes) }
        better = changes.result
        better = enclosed(better) if !inside && loose?(tree)
        better.equal?(code) ? code : readable(better) || code  # f (g (1), 2): with g(1) it's an error, and f(g(1), 2)
      end

      # Every part of a script, the outer ones before those in them. What is in a part for which the block says no isn't
      # looked at. (A script can have a hundred parts in one another, too many here for a function that calls itself.)
      # The block also gets the part's kind, what is in it, and a list for each function, to put into it what it likes.
      def each_part(part)
        parts, function = [part], []
        while (part = parts.pop)
          next function = part if Array === part  # that function has ended, this is the list of the one around it
          kind, inner = part.type, part.children
          next unless yield(part, kind, inner, function)
          parts, function = parts << function, [] if kind == :DEFN || kind == :DEFS
          parts.concat(inner.grep(NODE))
        end
      end

      # a, a.b = c, d: until Ruby 3.0 a.b was looked up when a had its new value.
      def look_up_later(part, changes)
        targets, new = part.children[1], []
        return unless NODE === targets
        targets.children.grep(NODE).each do |target|
          if target.type == :ATTRASGN && [target.children[0], target.children[2]].any? { |from| reads?(from, new) }
            changes.around(target, "GameTransfer::OldRuby::Place.new { |game_transfer_value| ",
                           " = game_transfer_value }.value")
          end
          new << (target.type == :ATTRASGN ? target.children[1].to_s.chomp("=").to_sym : target.children[0])
        end
      end

      def reads?(part, names)
        each_part(part) { |one| names.include?(one.children[one.type == :CALL ? 1 : 0]) ? (return true) : true }
        false
      end

      # x.y -= z rescue nil: "rescue" was for the whole line, since Ruby 2.4 it is for z. (With a plain x since 1.9.)
      def rescue_all(part, changes)
        value = part.children.last
        if SETS.include?(part.type)  # x -= z is read as x = x - z
          return unless NODE === value && value.type == :CALL && NODE === value.children[2]
          value = value.children[2].children[0]
        end
        return unless NODE === value && value.type == :RESCUE
        return unless changes.before(value) =~ /(?:[-+*\/%|&^]|<<|>>)=\s*\z/n  # not x += (z rescue nil)
        word = value.children[1]
        changes.put(part.first_lineno, part.first_column, "(")
        changes.put(word.first_lineno, word.first_column, ") ")
      end

      # a = *b, return *b: that was b itself, or the only thing in it. A list only if there is more than one thing in b.
      def take_one(part, changes)
        value = part.children.last
        value = value.children.compact.last if part.type == :ATTRASGN && NODE === value
        return unless NODE === value && value.type == :SPLAT && changes.at(value).start_with?("*")  # not [*b]
        changes.around(value, "GameTransfer::OldRuby.one(", ")")
      end

      def return_one(part, changes)  # the last "return" in a function isn't among the parts, only what is behind it
        return unless changes.at(part).start_with?("*") && changes.before(part) =~ /\breturn[ \t]*\z/n
        changes.around(part, "GameTransfer::OldRuby.one(", ")")
      end

      def one(*list)
        list.size > 1 ? list : list[0]
      end

      # "proc" was what "lambda" is today: "return" in it ended only the proc. Now it ends the function around it, and
      # if that isn't running any more, it is an error. Older games with Pokémon Essentials are full of such procs.
      def return_from_proc(part, changes)
        call, block = part.children
        return unless call.type == :FCALL && call.children[0] == :proc && returns?(block.children[2])
        return if changes.before(call) =~ /&\s*\z/n  # list.each(&proc { ... }) is only a block
        start = changes.at(block)[/\A(?:\{|do\b)[ \t]*(?:\|[^|\n]*\|)?/n]
        return unless block.children[1].nil? || start.end_with?("|")
        changes.put(block.first_lineno, block.first_column + start.size, " lambda {")
        changes.put(part.last_lineno, part.last_column - (start[0] == "{" ? 1 : 3), "}.call ")
      end

      def returns?(body)
        each_part(body) do |part|
          return true if part.type == :RETURN
          call = part.type == :ITER ? part.children[0] : nil  # "return" in a function in there is something else
          !%i[DEFN DEFS].include?(part.type) &&
            !(call && call.type == :FCALL && %i[proc lambda].include?(call.children[0]))
        end
        false
      end

      # x = name (1) + 2: that was name(1) + 2, now it is name((1) + 2). So are x = name (1), 2 and x = name (): now
      # they are name(1, 2) and name(nil). See spaced_call?
      def close_up(part, changes)
        given = part.children[CALLS[part.type]]
        return unless NODE === given && changes.at(given).start_with?("(")
        return unless changes.before(given) =~ /[\w?!]([ \t]+)\z/n
        blank, list = $1.size, %i[LIST ARRAY].include?(given.type) ? given.children.compact : [given]
        unless list[0].type == :BEGIN  # nothing in the brackets
          return if list.size == 1 && !changes.at(list[0]).start_with?("(")  # name (1): the same
          return if part.type == :FCALL && changes.before(part) =~ /(?:\A|[;(])[ \t]*\z/n && changes.begins?(part)
        end
        changes.put(given.first_lineno, given.first_column - blank, "", blank)
      end

      # text.size * 12 is how wide a text is drawn, name.size / 3 the number of Chinese characters in it: the size of a
      # text was the number of its bytes, three for each of those. Now it is the number of its characters, and the text
      # would get a third of the place. Only here: elsewhere it may go with text[0, 5], which counts characters today.
      def count_bytes(part, changes)
        return unless measure?(part)
        parts = [part]
        while (one = parts.pop)
          from, name, given = one.children
          if one.type == :OPCALL && %i[+ - * / -@].include?(name)
            next if one != part && measure?(one)  # it has its own turn
            parts.concat([from, *given&.children].grep(NODE))
          elsif one.type == :CALL && %i[max min].include?(name) && %i[LIST ARRAY].include?(from.type)
            parts.concat(from.children.grep(NODE))
          elsif one.type == :CALL && %i[size length].include?(name) && given.nil?
            changes.put(one.last_lineno, changes.until(one).rindex(name.to_s), "game_transfer_")
          end
        end
      end

      def measure?(part)
        _, sign, given = part.children
        sign == :* || sign == :/ && given.children[0].type == :LIT && given.children[0].children[0] == 3
      end

      # A text was a row of bytes, three for each Chinese or Japanese character. A function that counts on it shows that
      # in one of these, and then all pieces and sizes of the same text in it are in bytes:
      #   name[3, 3] == "门"           a piece of just as many bytes as the other text has
      #   text[i] < 128                is it ASCII? (Also c = text[i] and c < 128.) Then text[i] is a number, too.
      #   text.size <= 66, text[0, 66]
      # And letter.size == 1 asks whether one character is ASCII. All of it may be about lists: see game_transfer_bytes.
      def look_at_bytes(parts, changes)
        calls, compared = %i[CALL OPCALL].map { |kind| parts.select { |part| part.type == kind } }
        return if calls.empty? || compared.empty?
        taken = parts.select { |part| SETS.include?(part.type) }
        numbers = compared.select { |part| EDGES.include?(number(part.children[2])) }
        numbers = numbers.flat_map { |part| from(part.children[0], taken, changes) }
        texts = numbers + compared.flat_map { |part| in_bytes(part, calls, changes) }
        found = calls.select { |call| (one_place?(call) ? numbers : texts).include?(changes.text(call.children[0])) }
        if parts.any? { |part| part.type == :LIT }
          letters = compared.select { |part| size?(part.children[0]) && (1..3) === number(part.children[2]) }
          letters.map! { |part| part.children[0] }
          found += letters.select { |call| %i[LVAR DVAR].include?(call.children[0].type) }
        end
        found.uniq { |call| [call.last_lineno, call.last_column] }.each do |call|
          changes.behind(call.children[0], ".game_transfer_bytes")
        end
        compared.each do |part|  # text[i] == ?a: that was a number, too
          one, _, other = part.children
          next unless changes.at(other).start_with?("?") && (from(one, taken, changes) & numbers).any?
          changes.put(other.last_lineno, other.last_column, ".ord")
        end
      end

      # Is it a piece or a size, a comparison, c = text[i] or a pattern?
      def counts?(kind, inner)
        case kind
        when :CALL then PIECES.include?(inner[1])
        when :OPCALL then COMPARED.include?(inner[1])
        when :LIT then Regexp === inner[0]
        else one_place?(inner.last)
        end
      end

      # name[3, 3] == "门", or text.size <= 66 where there is text[0, 66]: [name] or [text]
      def in_bytes(compared, calls, changes)
        one, sign, other = compared.children
        number, wide = number(other), other.children[0].children[0]
        return [] unless one.type == :CALL && PIECES.include?(one.children[1])
        text = changes.text(one.children[0])
        if size?(one)
          return [] unless number && number > 3 && number % 3 == 0
          pieces = calls.select { |call| given(call).map { |place| number(place) } == [0, number] }
          pieces.any? { |call| changes.text(call.children[0]) == text } ? [text] : []
        else
          same = %i[== !=].include?(sign) && String === wide && !wide.ascii_only? && given(one).size == 2
          same && number(given(one)[1]) == wide.bytesize ? [text] : []
        end
      end

      # The texts of which this is one byte: text[i], or c after c = text[i]
      def from(part, taken, changes)
        sets = taken.select { |set| set.children[0] == part.children[0] }
        (one_place?(part) ? [part] : sets.map { |set| set.children.last }).map { |one| changes.text(one.children[0]) }
      end

      # text[i], but not text[i, 1], text[0..2] or text[/a/]
      def one_place?(part)
        return false unless NODE === part && part.type == :CALL && part.children[1] == :[] && given(part).size == 1
        place = given(part)[0]
        !%i[DOT2 DOT3].include?(place.type) && !(place.type == :LIT && !number(place))
      end

      def size?(part)
        part.type == :CALL && %i[size length].include?(part.children[1])
      end

      def given(call)
        list = call.children[2]
        NODE === list ? list.children.grep(NODE) : []
      end

      # A number as it is written, also as the only thing in a list
      def number(part)
        part = part.children[0] if %i[LIST ARRAY].include?(part.type)
        part.children[0] if part.type == :LIT && Integer === part.children[0]
      end

      # /<(\w+)>/: \w was a letter, a digit, "_" and every character that isn't ASCII, too. Those are missing now.
      def all_letters(part, changes)
        return unless part.type == :DREGX || Regexp === part.children[0]
        changes.text(part).scan(/\\./mn) do |sign|
          next unless sign == "\\w"
          row, column = $`.count("\n"), $`[/[^\n]*\z/n].size
          column += part.first_column if row == 0
          changes.put(part.first_lineno + row, column, "[")
          changes.put(part.first_lineno + row, column + 2, "[^\\x00-\\x7f]]")
        end
      end

      # class X < Y, when there is an X with another parent: Ruby 1.8 made a new class then. mkxp-z goes on with the old
      # one, which has nothing of Y.
      def new_parent(part, changes)
        path, parent = part.children
        return unless NODE === parent && path.children[0].nil? && @again.include?(path.children.last)
        changes.around(parent, "GameTransfer::OldRuby.above(self, :#{path.children.last}, ", ")")
      end

      def above(place, name, parent)
        place = Object unless Module === place
        old = place.const_get(name, false) if place.const_defined?(name, false)
        place.send(:remove_const, name) if Class === old && old.superclass != parent
        parent
      end

      # Is a variable used outside of every class? For @@x, also in "class << Input", that is an error since Ruby 3.0.
      # For @x it is one in XP: "self" is nil there, which can't have variables any more.
      def loose?(tree)
        parts = [[tree, MAKER == 1 && @old ? LOOSE : LOOSE.first(2)]]
        while (part, kinds = parts.pop)
          next if part.type == :CLASS || part.type == :MODULE
          return true if kinds.include?(part.type)
          kinds = kinds.first(2) if %i[DEFN DEFS SCLASS].include?(part.type)  # "self" is something else in there
          part.children.grep(NODE).each { |child| parts << [child, kinds] }
        end
        false
      end

      # In "class Object" everything outside of a class means the same, and there both are allowed.
      def enclosed(code)
        begun("class Object;private", code.b.sub(/^__END__\r?(?:\n.*)?\z/mn, "\n") + "\nend", code.encoding)
      end

      # A script with something in front of it. That gets no line of its own if possible, because messages name the line
      # of an error. A first line that names the script's encoding stays the first.
      def begun(words, code, encoding = code.encoding)
        text = code.b.sub(/\A\xEF\xBB\xBF/n, "")
        text.sub(/\A(?:#[^\n]*coding[^\n]*\n)?/n) { "#{$&}#{words};#{"\n" if $'.start_with?("=begin")}" }
            .force_encoding(encoding)
      end

      # ---- 3. All scripts together ----

      def repair(scripts)
        before, $VERBOSE = $VERBOSE, nil  # Ruby's warnings come when mkxp-z reads the scripts
        scripts = scripts.select { |script| script[3].is_a?(String) }
        texts = scripts.map { |script| readable(script[3]) }
        there = texts.compact
        new = CFG["gameTransfer"].to_h["for_mkxpz"] || newer?(there)
        @old = MAKER < 3 && !new
        @again = @old ? twice(there) : []
        marks, asked = @old ? marks(there) : [], !new && !knows_mkxpz?(there)
        Object.const_set(:Hangup, Class.new(Exception)) if asked && MAKER == 1 && !defined?(Hangup)  # only XP has it
        texts = texts.map { |text| text && adapted(text, marks, asked) } unless new
        scripts.zip(texts) do |script, text|
          next if text.equal?(script[3])
          script[3] = text if text
          result = text ? "changed for" : "not readable by"
          System.puts("[game-transfer] script #{script[1]}: #{result} Ruby #{RUBY_VERSION}")
        end
        before_the_last(scripts)
      rescue StandardError => error
        failed(error)
      ensure
        $VERBOSE = before
      end

      # Better a game as it is than none
      def failed(error)
        System.puts("[game-transfer] the scripts couldn't be changed: #{error.class}: #{error.message}")
      end

      def adapted(code, marks, asked)
        text = marks.empty? ? code : marked(code, marks)
        text = version_told(text) if asked
        text = unpacking(text) if @old
        text = code if text != code && complaint(text)
        text = meaning(text)
        text == code ? code : text
      rescue StandardError, SyntaxError  # a script that isn't as usual is no reason to stop the game
        code
      end

      # Is there something in the scripts that the Ruby of the time couldn't read? Then the game has got a newer one,
      # and everything in it means what it means today.
      def newer?(texts)
        kinds = MAKER == 3 ? [:QCALL] : [:QCALL, :LAMBDA]
        any_part?(texts, /&\.[a-z_]|->/n) { |part| kinds.include?(part.type) }
      end

      # Do the scripts ask for mkxp-z? Then they know in which program they are, and its Ruby. (Comments don't count.)
      def knows_mkxpz?(texts)
        any_part?(texts, /mkxp|\bSystem\s*(?:\.|::)/ni) do |part|
          from, name = part.children
          part.children.any? { |child| (Symbol === child || String === child) && child =~ /mkxp/i } ||
            NODE === from && from.children == [:System] &&
              %i[is_mac? is_linux? is_windows? platform data_directory uptime VERSION].include?(name)
        end
      end

      def any_part?(texts, sign)
        texts.each do |text|
          next unless text.b =~ sign
          each_part(RubyVM::AbstractSyntaxTree.parse(text)) { |part| yield(part) ? (return true) : true }
        end
        false
      end

      # The names of the classes that get another parent than they had
      def twice(texts)
        parents, again = {}, []
        texts.each do |text|
          text.b.scan(KIND) do |name, parent|
            there = Object.const_get(name) if Object.const_defined?(name)
            parents[name] ||= Class === there ? there.superclass.to_s : parent || "Object"
            again |= [name.to_sym] if parent && parent != parents[name]
          end
        end
        again
      end

      # Message scripts mark places in a text with bytes that are no characters: "\x83[5]" or "\203[5]", and look for
      # them with when "\x83". Today that breaks the text, and the next search in it is an error. A character that
      # nobody writes does the same: "\u{f0083}[5]". Here: which bytes the scripts use for that.
      def marks(texts)
        texts = texts.map(&:b).grep(MARK)
        asked = texts.flat_map { |text| text.scan(ASKED) }.flat_map { |line| line.scan(/#{MARK}(?=")/n) }
        (asked + texts.flat_map { |text| text.scan(GIVEN).flatten }).map { |mark| byte(mark) }.uniq
      end

      def marked(code, marks)
        text = code.b.gsub(/#{MARK}(?=["\[<(#])/n) do |mark|
          marks.include?(byte(mark)) ? format('"\u{f00%x}', byte(mark)) : mark
        end
        text.force_encoding(code.encoding)
      end

      def byte(mark)
        mark[2] == "x" ? mark[3..-1].hex : mark[2..-1].oct
      end

      # Scripts for several RPG Makers see from Ruby's version in which one they are.
      def version_told(code)
        mine = MAKER == 3 ? "1.9.2" : "1.8.1"
        asked = /\bRUBY_VERSION(?=(?:\[[\d., ]+\])?[ \t]*[!=]=[ \t]*["']#{mine[0, 3]}|\s+when[ \t]+["']1\.)/n
        code.b.gsub(asked, mine.dump).force_encoding(code.encoding)
      end

      # Some first scripts start all the others themselves: eval(Zlib::Inflate.inflate($RGSS_SCRIPTS[n][2])), against an
      # error that XP makes when a script takes longer than ten seconds.
      def unpacking(code)
        code.b.gsub(/\beval\(\s*Zlib::Inflate\.inflate\(/n, "eval(GameTransfer::OldRuby.unpacked(")
            .force_encoding(code.encoding)
      end

      # The text of a script as it was changed here. Another one is text at least: for today's Ruby it would be bytes,
      # and every text in it, too.
      def unpacked(packed)
        script = $RGSS_SCRIPTS.to_a.find { |one| one[2] == packed }
        return script[3] if script
        text = Zlib::Inflate.inflate(packed).force_encoding(Encoding::UTF_8)
        text.valid_encoding? ? text : text.b
      end

      def uses?(sign)
        $RGSS_SCRIPTS.to_a.any? { |script| script[3].to_s.b =~ sign }
      end

      # The last script starts the game, or one before it that nobody comes back from. Everything else is there then.
      def before_the_last(scripts)
        return unless uses?(/@@|\bdef[ \t]+(?:\w+\.)?(?:getc|snap_to_bitmap)\b/n)
        starts = scripts.select { |script| script[3].b =~ /^[^#\n]*(?:\brgss_main\b|\$scene\.main\b)/n }
        last = scripts.select { |script| script[3].b =~ /^[ \t]*[^\s#]/n }.last(1)
        (starts | last).each do |script|
          code = begun("GameTransfer::OldRuby.settle", script[3])
          script[3] = code unless complaint(code)
        end
      end

      def settle
        ObjectSpace.each_object(Class) do |type|
          # When a class has @@x and its parent gets one later, both use the parent's. Since Ruby 3.0 that is an error.
          type.class_variables(false).each do |name|
            twice = (type.ancestors - [type]).any? { |above| above.class_variable_defined?(name) }
            type.remove_class_variable(name) if twice
          end
          read_numbers(type) if @old && type.method_defined?(:getc, false) && type.method_defined?(:read, false)
        end
        picture_of_screen if MAKER == 1
      rescue StandardError => error
        failed(error)
      end

      # text[5] was a number. Scripts have classes that read from a text as from a file, with a getc made of that, and
      # Marshal.load reads from them. Today it asks for getbyte.
      def read_numbers(type)
        its_own = type.method_defined?(:getbyte) && type.instance_method(:getbyte).source_location.to_a[0] != __FILE__
        return if its_own  # it knows a newer Ruby
        letter = type.instance_method(:getc)
        type.send(:define_method, :getc) do |*rest|
          found = letter.bind(self).call(*rest)
          String === found ? found.getbyte(0) : found
        end
        type.send(:alias_method, :getbyte, :getc)
      end

      # XP has no Graphics.snap_to_bitmap. Scripts bring one that lets a library of Windows make the picture. When that
      # doesn't, mkxp-z's own is right.
      def picture_of_screen
        theirs = Graphics.method(:snap_to_bitmap)
        Graphics.define_singleton_method(:snap_to_bitmap) { |*rest| theirs.call(*rest) || PICTURE.call }
      end

      # ---- 4. Scripts in events ----

      # Those of a map, of the common events or of the monsters' battles
      def repair_events(data)
        before, $VERBOSE = $VERBOSE, nil
        parts = RPG::Map === data ? data.events.values : Array === data ? data : []
        parts.each do |part|
          pages = RPG::CommonEvent === part ? [part] : RPG::Event === part || RPG::Troop === part ? part.pages : []
          pages.each do |page|
            repair_commands(page.list)
            repair_route(page.move_route) if RPG::Event === part
          end
        end
        data
      rescue StandardError  # a file that isn't as usual is no reason to stop the game
        data
      ensure
        $VERBOSE = before
      end

      def repair_commands(list)
        list.each_with_index do |command, i|
          given = command.parameters
          case command.code
          when 355  # the first line of a script, and each 655 behind it is one more
            lines = [command] + list.drop(i + 1).take_while { |more| more.code == 655 }
            texts = lines.map { |line| "#{line.parameters[0]}\n" }
            code = texts.join
            changed = today(code)
            next if changed.equal?(code)
            changed = changed.lines
            lines.zip(texts) { |line, text| line.parameters[0] = changed.shift(text.b.count("\n")).join.chomp }
          when 111 then given[1] = today(given[1]) if given[0] == 12  # a condition
          when 209 then repair_route(given[1])
          end
        end
      end

      def repair_route(route)
        route.list.each { |step| step.parameters[0] = today(step.parameters[0]) if step.code == 45 }
      end

      def today(code)
        text = readable(code)
        text = meaning(text, true) if text && @old
        text.nil? || text == code ? code : text
      end
    end

    # Places in a script where something is put in or taken out
    class Changes
      def initialize(code)
        @code, @lines, @places = code, code.b.lines, []
      end

      # The rest of the line where a part begins, and what is before it
      def at(part)
        @lines[part.first_lineno - 1][part.first_column..-1]
      end

      def before(part)
        @lines[part.first_lineno - 1][0...part.first_column]
      end

      # A part, and what is before its end
      def text(part)
        lines = @lines[(part.first_lineno - 1)..(part.last_lineno - 1)]
        lines[-1] = lines[-1][0...part.last_column]
        lines[0] = lines[0][part.first_column..-1]
        lines.join
      end

      def until(part)
        @lines[part.last_lineno - 1][0...part.last_column]
      end

      def begins?(part)
        @parts ||= OldRuby.tokens(@code)
        OldRuby.begins?(@parts, @parts.index { |place, _| place == [part.first_lineno, part.first_column] })
      end

      # When two parts begin at the same place, the outer one is found first and stays in front. When they end there,
      # the inner one does.
      def put(line, column, text, size = 0, order = @places.size)
        @places << [line, column, order, size, text]
      end

      # Behind a part, if a call follows there: "text [0, 3]" was one, too
      def behind(part, text)
        rest = @lines[part.last_lineno - 1][part.last_column..-1]
        return unless rest =~ /\A(?:([ \t]*)\[|[ \t]*\.)/n
        put(part.last_lineno, part.last_column, text, $1.to_s.size)
      end

      def around(part, before, behind)
        put(part.first_lineno, part.first_column, before)
        put(part.last_lineno, part.last_column, behind, 0, -@places.size)
      end

      def result
        return @code if @places.empty?
        @places.sort.reverse_each { |line, column, _, size, text| @lines[line - 1][column, size] = text }
        @lines.join.force_encoding(@code.encoding)
      end
    end

    # A text as Ruby 1.8 saw it, see look_at_bytes
    class Bytes
      def initialize(text)
        @text = text
      end

      def [](place, *size)
        return @text[place, *size] unless Numeric === place || Range === place
        return @text.getbyte(place) if size.empty? && Numeric === place
        piece = @text.byteslice(place, *size)
        piece && piece.bytesize == 1 && !piece.ascii_only? ? piece.b : piece  # as a text, a search in it is an error
      end
      alias_method :slice, :[]

      def size
        @text.bytesize
      end
      alias_method :length, :size
    end

    # See look_up_later
    class Place
      def initialize(&set)
        @set = set
      end

      def value=(value)
        @set.call(value)
      end
    end

    PICTURE = Graphics.method(:snap_to_bitmap) if defined?(Graphics) && Graphics.respond_to?(:snap_to_bitmap)
  end
end

GameTransfer::OldRuby.repair($RGSS_SCRIPTS.to_a)
unless GameTransfer::MAKER == 3
  module Kernel
    alias_method :game_transfer_read_data, :load_data

    def load_data(*args)
      GameTransfer::OldRuby.repair_events(game_transfer_read_data(*args))
    end
    module_function :load_data, :game_transfer_read_data
  end
end

# ---- Functions -------------------------------------------------------------------------------------------------------
# Games extend such functions with alias, so here the old ones get another name, too.

# Since Ruby 2.7 these texts can't be changed any more. The scripts that come with VX Ace do that: Window_Base makes
# text.to_s.clone and works on it, so the whole game would stop when a window is given nothing (nil) to write.
[NilClass, TrueClass, FalseClass].each do |type|
  type.class_eval do
    alias_method :game_transfer_to_s, :to_s

    def to_s
      game_transfer_to_s.dup
    end
  end
end

# A single % at the end of a format was a %: sprintf("%d%", 50) gave "50%". Since Ruby 2.5 it is an error.
module Kernel
  alias_method :game_transfer_sprintf, :sprintf

  def sprintf(text, *values)
    game_transfer_sprintf(text, *values)
  rescue ArgumentError  # "incomplete format specifier"; any other error comes once more here
    game_transfer_sprintf("#{text}%", *values)
  end
  alias_method :format, :sprintf
  module_function :sprintf, :format, :game_transfer_sprintf
end

class String
  alias_method :game_transfer_percent, :%

  def %(values)
    game_transfer_percent(values)
  rescue ArgumentError
    "#{self}%".game_transfer_percent(values)
  end
end

# mkxp-z lets everybody call private functions. So window.select(1) ended in Ruby's own select, which waits for files,
# when the window had only a method_missing for it.
module Kernel
  alias_method :game_transfer_select, :select

  def select(*lists, &block)
    files = lists.size == 4 || lists.first(3).any? { |list| Array === list && list[0].respond_to?(:to_io) }
    files ? game_transfer_select(*lists) : super
  end
  private :select, :game_transfer_select
end

# The class of 5 was Fixnum, and scripts make names of functions with it: "draw_#{value.class}".
if GameTransfer::OldRuby.uses?(/["'_:]Fixnum\b|Fixnum["']/n)
  class << Integer
    def to_s
      equal?(Integer) ? "Fixnum" : super
    end
  end
end

if GameTransfer::MAKER == 3
  # ruby_classic_wrap.rb gives everything the "id" and "type" of Ruby 1.8. In VX Ace that was an error, and scripts
  # count on it: (equips[0].id rescue 0) is 0 for an empty hand, not nil's 4.
  [NilClass, TrueClass, Object].each do |type|
    %i[id type].each { |name| type.send(:remove_method, name) if type.method_defined?(name, false) }
  end
else
  class Array
    def nitems  # how many aren't nil
      count { |item| !item.nil? }
    end
  end

  class << Thread  # "no other thread now, please", around a few quick lines
    attr_accessor :critical
  end

  # Pokémon Essentials has a function "using". Since Ruby 2.0 every class has one of its own, which would be called
  # there.
  if GameTransfer::OldRuby.uses?(/^[ \t]*def[ \t]+using\b/n)
    Module.send(:remove_method, :using)
    TOPLEVEL_BINDING.receiver.singleton_class.send(:remove_method, :using)
  end
end

if GameTransfer::OldRuby.old
  class Array
    def to_s  # ["a", 1].to_s was "a1"
      join
    rescue ArgumentError, EncodingError  # it is in itself, or has bytes and characters in it
      inspect
    end
  end

  class Object
    def to_a  # 5.to_a, rect.to_a: a list with it
      [self]
    end

    def game_transfer_size  # see count_bytes
      self.size
    end

    def game_transfer_length
      self.length
    end

    def game_transfer_bytes  # see look_at_bytes
      self
    end
  end

  # 1.1 * 3 was shown as 3.3, because there were 15 digits at most. Now it is 3.3000000000000003.
  class Float
    alias_method :game_transfer_to_s, :to_s

    def to_s
      text = game_transfer_to_s
      text.size > 16 && abs < 1e15 ? "%.15g" % self : text
    end
    alias_method :inspect, :to_s
  end

  # A text was a list of its lines: text.each { |line| ... }, text.to_a
  # text[0] was a number, 97 for "a". Scripts calculate with it: text[0] - 97, text[0] - ?a, "abc".include?(text[0])
  class String
    include Enumerable
    alias_method :each, :each_line
    alias_method :game_transfer_size, :bytesize
    alias_method :game_transfer_length, :bytesize
    alias_method :game_transfer_include?, :include?

    def game_transfer_bytes
      GameTransfer::OldRuby::Bytes.new(self)
    end

    def -(other)
      size == 1 ? getbyte(0) - (String === other ? other.getbyte(0) : other) : super
    end

    def include?(other)
      Integer === other ? bytes.include?(other) : game_transfer_include?(other)
    end
  end
end
