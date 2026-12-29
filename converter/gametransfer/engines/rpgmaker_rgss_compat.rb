# encoding: utf-8
# Game Transfer: small things that games made for Windows expect. Runs after mkxp-z's win32_wrap.rb, which answers the
# usual questions about keys, mouse and window. Any other Windows function returns 0 and is named once in the log
# ("[Win32API] ..."), so a game goes on without what it was for.
#
# The checklist says what works: ANSWERED in rpgmaker_rgss.py lists the functions here and in win32_wrap.rb.
#
# At the end: where mkxp-z's own classes differ from RPG Maker's in a way that stops games.

module GameTransfer
  MAKER = CFG["rgssVersion"].to_i  # 1: RPG Maker XP, 2: VX, 3: VX Ace. (Scripts may have an RGSS_VERSION of their own.)
end

module Win32API_Impl
  @unanswered = {}

  # The module with the functions of a library. As on Windows, it may be in a folder, and its name may have any case and
  # ".dll" or not.
  def self.place(library)
    name = library.to_s.b.split(/[\\\/]/n).last.to_s.downcase.sub(/\.dll\z/n, "")
    return KGL2_Impl if name == "kgl2.klib" && defined?(KGL2_Impl)  # mkxp-z's kgl2_wrap.rb
    known = constants.find { |constant| constant.to_s.downcase == name }
    known && const_get(known)
  end

  # What answers a function. When there is none of that name, the one with an A at the end is meant, as in Ruby for
  # Windows. The classes here are named like the functions, with a capital at the beginning.
  def self.answer(library, function)
    place = place(library)
    names = [function.to_s, "#{function}A"].map { |name| name.sub(/\A[a-z]/) { |letter| letter.upcase } }
    known = place && names.find { |name| name =~ /\A[A-Z]\w*\z/ && place.const_defined?(name, false) }
    return lambda { |args| unanswered("[#{library}:#{function}]", args) } unless known
    found = place.const_get(known).new
    place.name == "KGL2_Impl" ? lambda { |args| found.call(*args) } : found
  end

  def self.unanswered(name, args)
    System.puts("[Win32API] #{name} #{args.inspect}"[0, 200]) unless @unanswered[name]
    @unanswered[name] = true
    0
  end

  module Arguments
    # A text up to its end mark, as bytes. nil when it is something else.
    def text(value)
      value.is_a?(String) ? value.b[/\A[^\0]*/n] : nil
    end

    def path(name)
      text(name).force_encoding(Encoding::UTF_8)
    end

    # Put bytes into the text that the game made for the answer, as far as it has room. Returns how many.
    def fill(buffer, data)
      encoding, data = buffer.encoding, data.b.byteslice(0, buffer.bytesize)
      buffer.force_encoding(Encoding::BINARY)[0, data.bytesize] = data
      buffer.force_encoding(encoding)
      data.bytesize
    end
  end

  module Kernel32
    # Many settings scripts keep fullscreen, volume and so on in Game.ini or a file like it, through these functions.
    module Ini
      extend Arguments

      def self.lines(name)
        File.file?(path(name)) ? File.binread(path(name)).split(/\r\n|\n|\r/n) : []
      end

      # [line of "[section]" or nil, line of "key=" or nil, first line after the section]
      def self.find(lines, section, key)
        title = "[#{text(section)}]".b.downcase
        head = lines.index { |line| line.strip.downcase == title }
        return [nil, nil, lines.size] unless head
        rest = (head + 1...lines.size)
        stop = rest.find { |i| lines[i].lstrip.start_with?("[".b) } || lines.size
        wanted = text(key).downcase
        at = (head + 1...stop).find { |i| lines[i].include?("=") && lines[i][/\A[^=]*/n].strip.downcase == wanted }
        [head, at, stop]
      end

      # nil when there is no such entry, or when the game asks for a list of all of them (0 instead of a name)
      def self.get(section, key, name)
        return nil unless [section, key, name].all? { |value| value.is_a?(String) }
        lines = lines(name)
        _head, at, = find(lines, section, key)
        at && lines[at][/=(.*)\z/n, 1].strip.sub(/\A(["'])(.*)\1\z/n, '\2')
      end

      def self.set(section, key, value, name)
        lines = lines(name)
        head, at, stop = find(lines, section, key)
        entry = "#{text(key)}=#{text(value)}".b
        if value.is_a?(String)
          at ? lines[at] = entry : head ? lines.insert(stop, entry) : lines.push("[#{text(section)}]".b, entry)
        elsif at
          lines.delete_at(at)
        end
        # Not "\r\n": a game that reads the file without "b" gets "\n" on Windows (lines() in saves.rb)
        File.binwrite(path(name), lines.join("\n".b) + "\n".b)
      end
    end

    class GetPrivateProfileStringA
      include Arguments

      def call(args)
        section, key, default, buffer, size, name = args
        return 0 unless buffer.is_a?(String)
        size = [size.to_i, buffer.bytesize].min
        value = (Ini.get(section, key, name) || text(default) || "").byteslice(0, [size - 1, 0].max)
        fill(buffer, value + "\0") if size > 0
        value.bytesize
      end
    end

    class GetPrivateProfileIntA
      def call(args)
        section, key, default, name = args
        value = Ini.get(section, key, name)
        value ? value.to_i : default.to_i
      end
    end

    class WritePrivateProfileStringA
      def call(args)
        section, key, value, name = args
        return 0 unless section.is_a?(String) && key.is_a?(String) && name.is_a?(String)
        Ini.set(section, key, value, name)
        1
      rescue SystemCallError
        0
      end
    end

    class CopyFileA  # saves.rb gives IO.copy_stream the right folders
      include Arguments

      def call(args)
        return 0 unless args[0].is_a?(String) && args[1].is_a?(String)
        from, to = path(args[0]), path(args[1])
        return 0 if !File.file?(from) || (args[2].to_i != 0 && File.exist?(to))
        IO.copy_stream(from, to)
        1
      rescue SystemCallError
        0
      end
    end

    # Scripts that keep a picture of the screen with every save, or change pictures quickly, get at a picture's points
    # through the memory of the Windows program: they start at [[[object_id * 2 + 16] + 8] + 16]. A script like that is
    # in very many games. Here each picture has a made-up address for its points and one for a structure in which those
    # steps lead to them, and the points themselves come from mkxp-z's Bitmap#raw_data. Elsewhere nothing happens.
    class RtlMoveMemory
      include Arguments
      PLACES = 64  # as many pictures have an address at the same time
      STRUCTURES, ITS_SIZE = 0x10000000, 64
      POINTS, ROOM = 0x40000000, 0x02000000
      IDS = Array.new(PLACES)  # the pictures' object_id
      USED = [-1]

      def call(args)
        to, from, size = args[0], args[1], args[2].to_i
        return 0 if size <= 0
        data = from.is_a?(String) ? from.b.byteslice(0, size) : read(from.to_i & 0xFFFFFFFF, size)
        return 0 unless data
        to.is_a?(String) ? fill(to, data) : write(to.to_i & 0xFFFFFFFF, data)
      end

      private

      def read(address, size)
        if address >= POINTS
          points(address, size) { |lines, at| return lines.byteslice(at, size) }
        elsif address >= STRUCTURES
          place, at = (address - STRUCTURES).divmod(ITS_SIZE)
          to = { 8 => address + 8, 32 => POINTS + place * ROOM }[at]
        else
          place = place((address - 16) / 2)
          to = place && STRUCTURES + place * ITS_SIZE
        end
        to && [to].pack("L").byteslice(0, size)
      end

      def write(address, data)
        return 0 if address < POINTS
        points(address, data.bytesize) do |lines, at|
          data = data.byteslice(0, lines.bytesize - at)
          lines[at, data.bytesize] = data
          lines
        end
        data.bytesize
      end

      def place(id)
        return nil unless ObjectSpace._id2ref(id).is_a?(Bitmap)
        known = IDS.index(id)
        return known if known
        USED[0] = (USED[0] + 1) % PLACES
        IDS[USED[0]] = id
        USED[0]
      rescue RangeError  # there is no such object
        nil
      end

      # Gives the block the lines of the picture that are at this address, and where in them it is. What the block
      # returns is put into the picture.
      def points(address, size)
        place, at = (address - POINTS).divmod(ROOM)
        picture = IDS[place] && ObjectSpace._id2ref(IDS[place])
        width = picture ? picture.width * 4 : 0
        first, last = at / [width, 1].max, (at + size - 1) / [width, 1].max
        return if !picture || first >= picture.height
        last = [last, picture.height - 1].min
        all = picture.raw_data
        start, length = (picture.height - 1 - last) * width, (last - first + 1) * width
        lines = yield turn(all.byteslice(start, length), width), at - first * width
        all[start, length] = turn(lines, width)
        picture.raw_data = all
      rescue RangeError
        nil
      end

      # Windows has the lowest line first and in it blue, green, red, alpha; mkxp-z the highest and red, green, blue.
      def turn(lines, width)
        lines = (0...lines.bytesize / width).map { |y| lines.byteslice(y * width, width) }.reverse.join
        lines.unpack("N*").map! { |c| (c & 0xFF00FF) | (c >> 16 & 0xFF00) | (c << 16 & 0xFF000000) }.pack("N*")
      end
    end

    # Text from the player's Windows (code page 0) to UTF-8 (65001) and back, always by way of UTF-16. Everything that
    # came from Windows then is UTF-8 here, file names for example, so what can be read as UTF-8 is. Only texts that the
    # game brings are still in the encoding of its country.
    class MultiByteToWideChar
      include Arguments
      PAGES = { 932 => "Windows-31J", 936 => "GBK", 949 => "CP949", 950 => "Big5", 1252 => "Windows-1252" }

      def call(args)
        page, _flags, text, size, buffer, room = args
        return 0 unless text.is_a?(String)
        bytes = size.to_i < 0 ? text(text) + "\0" : text.b.byteslice(0, size)
        plain = bytes.dup.force_encoding(Encoding::UTF_8)
        plain = bytes.force_encoding(PAGES[page] || country) unless plain.valid_encoding? || page == 65001
        wide = plain.encode(Encoding::UTF_16LE, :invalid => :replace, :undef => :replace)
        return wide.bytesize / 2 if room.to_i == 0 || !buffer.is_a?(String)
        fill(buffer, wide.byteslice(0, room * 2)) / 2
      end

      def country
        (CFG["gameTransfer"] || {})["encoding"] || "Windows-31J"
      end
    end

    class WideCharToMultiByte
      include Arguments

      def call(args)
        page, _flags, wide, size, buffer, room = args
        return 0 unless wide.is_a?(String)
        units = wide.unpack("v*")
        units = size.to_i < 0 ? units.take_while { |unit| unit != 0 } + [0] : units.first(size)
        to = MultiByteToWideChar::PAGES[page] || Encoding::UTF_8
        text = units.pack("v*").force_encoding(Encoding::UTF_16LE).encode(to, :invalid => :replace, :undef => :replace)
        return text.bytesize if room.to_i == 0 || !buffer.is_a?(String)
        fill(buffer, text.byteslice(0, room))
      end
    end

    class GetTickCount  # games wait for this one to go on
      def call(_args)
        Process.clock_gettime(Process::CLOCK_MONOTONIC, :millisecond) & 0x7FFFFFFF
      end
    end

    class Sleep
      def call(args)
        sleep(args[0].to_i.clamp(0, 10_000) / 1000.0)
        0
      end
    end
  end

  module User32
    class GetActiveWindow  # the number that win32_wrap.rb gives the game's window
      def call(_args)
        42
      end
    end
    GetForegroundWindow = GetFocus = GetActiveWindow

    class FindWindowExA  # the next window after args[1]. Pokémon Essentials looks for the game's window that way.
      def call(args)
        args[1].to_i == 0 && args[2] == "RGSS Player" ? 42 : 0
      end
    end

    class GetSystemMetrics
      def call(args)
        { 0 => Graphics.display_width, 1 => Graphics.display_height }[args[0]] || 0
      end
    end

    # These three are in win32_wrap.rb, too, but don't answer there what Windows does.
    class GetKeyState  # the highest bit says that the key is down. (1, as there, means: it is up, but switched on.)
      def call(args)
        common_keystate(args[0]) == 1 ? -128 : 0
      end
    end

    class GetAsyncKeyState  # here the lowest bit counts, too: the key went down since the last question
      DOWN = {}

      def call(args)
        before, now = DOWN[args[0]], common_keystate(args[0]) == 1
        DOWN[args[0]] = now
        now ? (before ? 0x8000 : 0x8001) : 0
      end
    end

    class ShowCursor  # how many times more it was shown than hidden
      COUNT = [0]

      def call(args)
        COUNT[0] += args[0].to_i == 0 ? -1 : 1
        Graphics.show_cursor = COUNT[0] >= 0
        COUNT[0]
      end
    end
  end

  module Shell32  # where the user's folders are. saves.rb has some of its own for that.
    FOLDERS = { 0x00 => "Desktop", 0x05 => "Documents", 0x10 => "Desktop", 0x1A => "AppData/Roaming",
                0x1C => "AppData/Local" }

    class SHGetFolderPathA
      include Arguments

      def call(args)
        answer(args[1], args[4])
        0
      end

      # Any other number: the user's folder itself. The higher bits only say that the folder has to be made.
      # Games leave 260 bytes for a path, and each character of a Chinese title needs three. If that isn't enough, the
      # path begins at the save folder, which is the current one.
      def answer(number, buffer)
        return unless buffer.is_a?(String)
        name = FOLDERS[number.to_i & 0xFF] || ""
        folder, short = [GameTransfer.windows(name), "Windows/" + name].map { |path| encoded(path + "\0") }
        fill(buffer, folder.bytesize <= buffer.bytesize ? folder : short)
      end

      def encoded(path)
        path
      end
    end

    class SHGetSpecialFolderPathA < SHGetFolderPathA
      def call(args)
        answer(args[2], args[1])
        1
      end
    end

    class SHGetFolderPathW < SHGetFolderPathA  # for scripts that want the path in Unicode
      def encoded(path)
        path.encode(Encoding::UTF_16LE)
      end
    end

    class SHGetSpecialFolderPathW < SHGetSpecialFolderPathA
      def encoded(path)
        path.encode(Encoding::UTF_16LE)
      end
    end
  end

  module Winmm
    TimeGetTime = Kernel32::GetTickCount
  end
end

# win32_wrap.rb takes the names for constants of Ruby. For "System/fmodex", "7z.dll" or "_lopen" that stops the game.
if defined?(Win32API)
  class Win32API
    def initialize(library, function, *)
      @game_transfer_answer = Win32API_Impl.answer(library, function)
    end

    def call(*args)
      @game_transfer_answer.call(args)
    end
    alias_method :Call, :call  # Ruby on Windows has both
  end
end

# Scripts for the whole keyboard bring an Input.update of their own. But mkxp-z looks at the keys only in the one that
# it has itself. When a game doesn't come to that one any more, the functions for keys above call it: otherwise no key
# would ever be down for them.
if defined?(Input) && Input.respond_to?(:raw_key_states)
  module GameTransfer
    LOOK, KEYS, PRESSED = %i[update raw_key_states press?].map { |name| Input.method(name) }
    BUTTONS = { 1 => Input::MOUSELEFT, 2 => Input::MOUSERIGHT, 4 => Input::MOUSEMIDDLE }
    @asked = 0  # in how many pictures since mkxp-z's Input.update ran

    def self.looked
      @asked = 0
    end

    def self.keys
      @asked += 1
      LOOK.call if @asked > 3
      KEYS.call
    end
  end

  class << Input
    alias_method :game_transfer_update, :update

    def update(*rest)
      GameTransfer.looked
      game_transfer_update(*rest)
    end
  end

  # These two are win32_wrap.rb's. It forgets $win32KeyStates with every new picture.
  def get_raw_keystates
    $win32KeyStates ||= GameTransfer.keys
  end

  alias game_transfer_keystate common_keystate
  def common_keystate(key)
    button = GameTransfer::BUTTONS[key]
    return game_transfer_keystate(key) unless button
    get_raw_keystates
    GameTransfer::PRESSED.call(button) ? 1 : 0
  end
end

# DL, Ruby's library for the memory of a program, was part of VX Ace. Scripts for the whole keyboard use one thing of
# it: a place for 256 bytes, which they give to GetKeyboardState. Here the "address" is the text with these bytes
# itself, which is what the functions above take. Anything else in DL stays the error that it is without it.
if GameTransfer::MAKER == 3 && !defined?(DL)
  module DL
    def self.malloc(size)
      "\0".b * size
    end

    class CPtr
      def initialize(place, *)
        raise NameError, "uninitialized constant DL (only a place for bytes is there)" unless String === place
        @bytes = place
      end

      def to_i
        @bytes
      end

      def [](at, size = nil)
        return @bytes.byteslice(at, size) if size
        byte = @bytes.getbyte(at).to_i
        byte > 127 ? byte - 256 : byte
      end

      def []=(at, byte)
        @bytes.setbyte(at, byte)
      end
    end
  end
end

# RPG Maker takes anything for yes but nil and false: font.shadow = 1. mkxp-z only takes true, false and nil.
kinds = %i[Sprite Plane Viewport Tilemap Window Font].select { |name| Object.const_defined?(name) }
kinds.map { |name| Object.const_get(name) }.flat_map { |kind| [kind, kind.singleton_class] }.each do |place|
  yes_or_no = /\A(?:visible|mirror|active|pause|stretch|arrows_visible|(?:default_)?(?:bold|italic|outline|shadow))=\z/
  place.instance_methods(false).grep(yes_or_no).each do |name|
    place.class_eval("alias_method :game_transfer_#{name}, :#{name}
                      def #{name}(value) self.game_transfer_#{name} value ? true : false end", __FILE__, __LINE__ - 1)
  end
end

# What a script has forgotten (a sprite without dispose, that nothing knows any more) disappeared within a second or so,
# because Ruby looked for such things all the time. Today it stays for minutes, a menu's picture over the map. So Ruby
# is told to look when a new scene appears.
#
# In VX and VX Ace there is more to it. When a viewport is disposed of, what is in it stays, and only isn't shown any
# more. mkxp-z stops the game at the next picture then ("disposed viewport"). And if a script forgets a viewport and its
# sprites, Ruby frees them in any order: a sprite without its viewport crashes the program, some scenes later. So a
# viewport is only hidden, and kept until nothing is in it any more. (In XP it takes along what is in it.)
if defined?(Graphics) && Graphics.respond_to?(:transition)
  module GameTransfer
    VIEWPORTS = {}.compare_by_identity  # each one => how many times nothing was in it
    @tidied, @limit = 0, 500

    class << self
      def tidy
        now = Process.clock_gettime(Process::CLOCK_MONOTONIC)
        return if now - @tidied < 1
        @tidied = now
        look_at_viewports if MAKER > 1
        GC.start
      end

      def new_viewport(viewport)
        look_at_viewports if VIEWPORTS.size >= @limit
        VIEWPORTS[viewport] = 0
      end

      def look_at_viewports
        used = {}.compare_by_identity
        CONTENTS.each do |kind, disposed, viewport|
          ObjectSpace.each_object(kind) do |thing|
            used[viewport.bind(thing).call] = true unless disposed.bind(thing).call
          end
        end
        used.delete(nil)
        VIEWPORTS.update(used).each_key.to_a.each do |viewport|
          times = VIEWPORTS[viewport] = used[viewport] ? 0 : VIEWPORTS[viewport] + 1
          viewport.game_transfer_dispose if times > 0 && viewport.game_transfer_over?
          VIEWPORTS.delete(viewport) if times > 2 || times > 0 && viewport.game_transfer_over?
        end
        @limit = VIEWPORTS.size + 500
      end
    end
  end

  class << Graphics
    alias_method :game_transfer_transition, :transition

    def transition(*args)
      GameTransfer.tidy
      game_transfer_transition(*args)
    end
  end

  if GameTransfer::MAKER > 1
    GameTransfer::CONTENTS = [Sprite, Plane, Window, Tilemap].map do |kind|
      [kind, kind.instance_method(:disposed?), kind.instance_method(:viewport)]
    end

    class Viewport
      alias_method :game_transfer_initialize, :initialize
      alias_method :game_transfer_dispose, :dispose
      alias_method :game_transfer_disposed?, :disposed?

      def initialize(*args)
        game_transfer_initialize(*args)
        GameTransfer.new_viewport(self)
      end

      def dispose
        return if game_transfer_over?
        self.game_transfer_visible = false
        @game_transfer_over = true
        GameTransfer::VIEWPORTS[self] = 0
        nil
      end

      def disposed?
        @game_transfer_over || game_transfer_disposed?
      end
      alias_method :game_transfer_over?, :disposed?
    end
  end
end

# A new map has no pictures for battles: "". In mkxp-z it is nil, because it sets other variables than it reads.
if defined?(RPG::Map) && RPG::Map.method_defined?(:battleback1_name)
  class RPG::Map
    alias_method :game_transfer_initialize, :initialize

    def initialize(*size)
      game_transfer_initialize(*size)
      @battleback1_name = @battleback2_name = ""
    end
  end
end

# Main of the Japanese RPG Maker VX ends the game when Windows doesn't have the font "UmePlus Gothic", and there are
# others like it. mkxp-z only knows the fonts in the game's folder, but it takes another one for those that are missing.
if defined?(Font) && Font.respond_to?(:exist?)
  asked = /\b(?:unless|if[ \t(]*(?:not\b|!))[ \t(]*Font\.exist\?[ \t(]*["']([^"'\n]+)["']/n
  ends = /#{asked}[^\n]*\n(?:(?!\s*end\b)[^\n]*\n){0,5}?[^\n#]*\bexit\b|\bexit[ \t]+#{asked}/n
  fonts = $RGSS_SCRIPTS.to_a.flat_map { |script| script[3].to_s.b.scan(ends) }.flatten.compact.uniq
  unless fonts.empty?
    Font.singleton_class.class_eval do
      alias_method :game_transfer_exist?, :exist?
      define_method(:exist?) { |name| fonts.include?(name.to_s.b) || game_transfer_exist?(name) }
    end
  end
end
