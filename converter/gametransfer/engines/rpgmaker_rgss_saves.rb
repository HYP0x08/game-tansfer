# encoding: utf-8
# Game Transfer: the game's own folder is only read, everything the game writes goes into its save folder.
#
# On Windows these games write their saves next to the program. Here that is inside a signed app, which must not change,
# or the user's Windows game, which is only read. mkxp-z runs this file before the game's scripts (mkxp.json,
# "preloadScript"). docs/rpgmaker-xp-vx-ace.md explains the parts.
#
# - The save folder becomes the current folder. So whatever writes to a relative path writes there, also ways of writing
#   that nobody thought of here.
# - Reading looks in the save folder first and then in the game's folder: for Ruby's file functions with the changes to
#   them below, for pictures, sounds and load_data with mkxp-z's own list of folders.
# - The names in a list of files look as on Windows, whatever program has unpacked the game.
# - A file of the game that is changed is copied first. One that is deleted is not looked at any more, which is noted in
#   the save folder (DELETED), so that a deleted save doesn't come back at the next start.
require "unicode_normalize/normalize"

module GameTransfer
  SETTINGS = CFG["gameTransfer"] || {}
  START = Dir.pwd                                         # where mkxp-z found mkxp.json
  GAME = File.expand_path(SETTINGS["game"] || START)      # the game's own files
  SAVES = File.expand_path(SETTINGS["saves"] || System.data_directory).chomp("/")
  MEDIA = /\.(png|jpe?g|bmp|gif|ogg|oga|mp3|wav|flac|midi?)\z/i
  TEXTS = /\.(txt|ini|cfg|conf|csv|tsv|json|xml|ya?ml|html?|log|lang|rb)\z/i
  DELETED = ".game-transfer-deleted"
  SCRIPTS = File.join(File.dirname(__FILE__), "")          # this folder, as Ruby writes it in lists of calls
  # Variables that every Windows has, and what they name here, below "Windows" in the save folder
  PLACES = { "USERPROFILE" => "", "APPDATA" => "AppData/Roaming", "LOCALAPPDATA" => "AppData/Local",
             "TEMP" => "AppData/Local/Temp", "TMP" => "AppData/Local/Temp", "SYSTEMROOT" => "Windows",
             "WINDIR" => "Windows" }

  # Ruby's own functions, as they were before this file changed them
  EXIST, FOLDER, WRITABLE = File.method(:exist?), File.method(:directory?), File.method(:writable?)
  MKDIR, GLOB, COPY, TIME = Dir.method(:mkdir), Dir.method(:glob), IO.method(:copy_stream), File.method(:mtime)
  READ, WRITE, OPEN = IO.method(:binread), IO.method(:binwrite), Dir.method(:new)

  @gone = {}         # files of the game that aren't there any more, as far as the game knows
  @windows_text = {} # {path of a text of the game: whether its lines end with "\r\n"}
  @media_written = false

  class << self
    def make(folder)
      return if FOLDER.call(folder)
      make(File.dirname(folder))
      MKDIR.call(folder)
    rescue Errno::EEXIST
      nil
    end

    # What the game gave as a path, with / for Windows' \. nil when it isn't a path (a number, an open file).
    def text(path)
      path = path.to_s if defined?(Pathname) && Pathname === path
      return nil unless String === path
      path = utf8(path)
      path.include?("\\") ? path.tr("\\", "/") : path
    end

    # Texts without an encoding (ENV has them here) can't be joined with others. Some are in that of the game's country.
    def utf8(text)
      text = text.dup.force_encoding(Encoding::UTF_8) if text.encoding == Encoding::BINARY
      text = text.dup.force_encoding(SETTINGS["encoding"] || "Windows-31J") unless text.valid_encoding?
      text.encode(Encoding::UTF_8, :invalid => :replace, :undef => :replace, :replace => "_")
    end

    # A name as Windows has it, with é as one letter. Some programs that unpack games on a Mac write an e and an accent:
    # the same name for macOS, but not for a script that looks for it in a list.
    def composed(name)
      name.gsub(/\P{M}\p{M}+|[\u1100-\u11ff]+/) { |letters| letters.unicode_normalize(:nfc) }
    end

    # The same for all names of one file
    def key(name)
      composed(name).downcase
    end

    # Where a path is within the game's folder. The game may have made it from the current folder, which is the save
    # folder now. nil: somewhere else on this Mac.
    def inner(path)
      full = File.absolute_path(path)
      ROOTS.each do |root|
        return "." if full == root
        return full[root.size + 1..-1] if full.start_with?(root + "/")
      end
      nil
    end

    def mine(inner)
      inner == "." ? HERE : File.join(HERE, inner)
    end

    # The game's own file for a path within its folder, unless it is gone.
    def own(inner)
      file = inner == "." ? GAME : File.join(GAME, inner)
      file if !gone?(inner) && EXIST.call(file)
    end

    def gone?(inner)
      @gone[key(inner)]
    end

    def forget(inner)
      return unless own(inner)
      WRITE.call(File.join(HERE, DELETED), "#{date(inner)} #{inner}\n", :mode => "ab")
      @gone[key(inner)] = true
    end

    # What was deleted before. A file that has another date since then came with a new version of the game.
    def remember
      (SETTINGS["hidden"] || []).each { |name| @gone[key(name)] = true }  # saves: Game Transfer has copied them
      note = File.join(HERE, DELETED)
      return unless EXIST.call(note)
      READ.call(note).force_encoding(Encoding::UTF_8).each_line do |line|
        date, inner = line.chomp.split(" ", 2)
        @gone[key(inner)] = true if inner && own(inner) && date(inner) == date
      end
    end

    def date(inner)
      TIME.call(File.join(GAME, inner)).to_i.to_s
    end

    # The path to use for reading: in the save folder, else in the game's folder. For a missing file it is a path
    # that leads nowhere, so that the game gets the usual error.
    def reading(given)
      path = text(given)
      inner = path && inner(path)
      return path || given unless inner
      here = path.start_with?(GAME + "/") ? mine(inner) : path
      EXIST.call(mine(inner)) ? here : own(inner) || here
    end

    # The path to use for writing, always in the save folder. keep: what is in the file now is needed, too.
    def writing(given, keep = false)
      path = text(given)
      inner = path && inner(path)
      return path || given unless inner
      target = mine(inner)
      folder = File.dirname(inner)
      make(mine(folder)) if own(folder) && !FOLDER.call(mine(folder))
      if keep && !EXIST.call(target) && (original = own(inner))
        COPY.call(original, target)
      end
      @media_written = true if target =~ MEDIA
      path.start_with?(GAME + "/") ? target : path
    end

    # Is a file with this mode opened for writing, too? "rb", "a+", File::WRONLY | File::CREAT, ...
    def writes?(mode)
      return mode.to_s[/\A[^:]*/] =~ /[wa+]/ ? true : false unless Integer === mode
      mode & (File::WRONLY | File::RDWR | File::CREAT | File::APPEND | File::TRUNC) != 0
    end

    # The path to use for opening a file with this mode.
    def opening(given, mode)
      return reading(given) unless writes?(mode)
      writing(given, Integer === mode ? mode & File::TRUNC == 0 : mode[/\A[^:]*/] !~ /w/)
    end

    # What a game writes gets into the file as it is, as on Windows. The engine's Ruby makes UTF-8 of it first
    # (Encoding.default_internal). For data like Marshal.dump(200) that ends with an error.
    def unchanged(mode, options)
      said = [:binmode, :encoding, :external_encoding, :internal_encoding].any? { |key| options.key?(key) }
      said || String === mode && mode =~ /[b:]/ ? options : options.merge(:internal_encoding => nil)
    end

    # On Windows the lines of a file end with "\n" for a program that opens it without "b", although the file has
    # "\r\n". Here that is done for texts that came with the game: in any other file it would change data. What the game
    # wrote itself has to come back as it is, because nothing was changed when it was written.
    def lines(path, mode, options)
      plain = ["", "r"].include?(mode.to_s[/\A[^:]*/]) && String === path && path =~ TEXTS
      return options if !plain || options.key?(:binmode) || options.key?(:textmode)
      path.start_with?(GAME + "/") && windows_text?(path) ? options.merge(:textmode => true) : options
    end

    # Ruby's :textmode makes a "\n" of a single "\r", too. A file that has one is data, and so is one with a zero byte.
    def windows_text?(path)
      return @windows_text[path] if @windows_text.key?(path)
      data = READ.call(path)
      @windows_text[path] = data.include?("\r\n") && !data.include?("\0") && data !~ /\r(?!\n)/n
    rescue SystemCallError  # the game gets the error when it opens the file
      false
    end

    # A folder to go into: made in the save folder when only the game has it.
    def folder(given)
      path = text(given)
      inner = path && inner(path)
      return path || given unless inner
      make(mine(inner)) if own(inner) && FOLDER.call(own(inner))
      mine(inner)
    end

    # Options may also be the last of the other values, as a game's own function hands them on that takes *args.
    def options(rest, options)
      options.empty? && Hash === rest.last ? rest.pop : options
    end

    # What is in a folder of both together. nil: neither has it. (Ruby's Dir.entries itself uses Dir.open, which would
    # lead back to here; glob doesn't.)
    def names(given)
      path = text(given)
      inner = path && inner(path)
      return nil unless inner
      seen, found = {}, nil
      [mine(inner), own(inner)].compact.each do |folder|
        next unless FOLDER.call(folder)
        found ||= []
        ([".", ".."] | GLOB.call("*", File::FNM_DOTMATCH, :base => folder)).each do |name|
          name = composed(name)
          known = seen[name.downcase] || (folder != mine(inner) && gone?(inner == "." ? name : File.join(inner, name)))
          found << name unless known
          seen[name.downcase] = true
        end
      end
      found
    end

    # The same for any folder, with the usual error when there is none.
    def entries(given)
      names(given) || Dir.game_transfer_entries(text(given) || given)
    end

    def find(patterns, flags, options)
      patterns = Array === patterns ? patterns : [patterns]
      patterns.map { |pattern| glob(pattern, flags || 0, options[:base], options.fetch(:sort, true)) }.flatten(1)
    end

    def glob(pattern, flags, base, sort)
      options = sort ? {} : { :sort => false }
      pattern = utf8(pattern.to_s)
      if pattern.start_with?("/")
        root = ROOTS.find { |r| pattern.start_with?(r + "/") }
        return GLOB.call(pattern, flags, **options) unless root
        return glob(pattern[root.size + 1..-1], flags, root, sort).map { |name| File.join(root, name) }
      end
      inner = inner(text(base) || ".")
      return matching(pattern, flags, :base => base, **options) unless inner
      found = matching(pattern, flags, :base => mine(inner), **options)
      seen = {}
      found.each { |name| seen[name.downcase] = true }
      original = own(inner)
      more = original ? matching(pattern, flags, :base => original, **options) : []
      # A game's pattern may begin with "./": inner() gives such names the form that gone? knows. nil: with "../"
      more = more.reject { |name| seen[name.downcase] || gone?(inner(File.join(mine(inner), name)).to_s) }
      sort ? (found + more).sort : found + more
    end

    # Windows doesn't tell a from A in names. And a name with é may have an e and an accent on the disk: see composed
    def matching(pattern, flags, **options)
      apart = pattern.gsub(/[^\0-\x7f\u2000-\u2fff\uf900-\ufaff]/) { |letter| letter.unicode_normalize(:nfd) }
      found = [pattern, apart].uniq.flat_map do |form|
        loose = form.gsub(/\\.|\[[^\]]*\]|[A-Za-z]/) { |c| c.size == 1 ? "[#{c.downcase}#{c.upcase}]" : c }
        GLOB.call(loose, flags, **options)
      end
      found.map { |name| composed(name) }.uniq
    end

    # For pictures, which mkxp-z looks up by itself: it only knows paths within the game's folder.
    def picture(given)
      path = text(given)
      path && path.start_with?("/") && inner(path) || given
    end

    # Pictures, sounds and videos, for a block that lets mkxp-z read one. An empty name would end the whole program.
    def media(given)
      raise Errno::ENOENT, given if given == ""
      path = picture(given)
      begin
        yield path
      rescue Errno::ENOENT
        raise unless new_media?
        yield path
      end
    rescue SDLError => error  # a damaged picture. RPG Maker's error is one that a plain "rescue" in a game catches.
      raise RGSSError, error.message
    end

    # The video to play. mkxp-z knows only Ogg Theora and waits for ever for the first picture of any other. So those
    # are left out: nil.
    def video(given)
      path = text(given)
      return given unless path
      folder, name = File.split(composed(path))
      same = (names(folder) || []).select { |file| [file, File.basename(file, ".*")].any? { |one| one.casecmp?(name) } }
      same = same.map { |file| File.join(folder, file) }.reject { |file| FOLDER.call(reading(file)) }
      return given if same.empty?  # in an archive, or missing
      good = same.find { |file| READ.call(reading(file), 4096).to_s =~ /\AOggS.*\x80theora/mn }
      $stderr.puts "[game-transfer] video #{path}: left out, only Ogg Theora can be played" unless good
      good
    end

    # load_data, for a block that lets mkxp-z read a path within the game's folder.
    def data(given)
      path = text(given)
      inner = path && inner(path)
      return Marshal.load(READ.call(path || given)) unless inner
      raise Errno::ENOENT, path if gone?(inner) && !EXIST.call(mine(inner))
      begin
        yield inner
      rescue Errno::ENOENT
        known = System.desensitize(inner)  # upper and lower case matter in encrypted archives, not on Windows
        raise if known == inner
        yield known
      end
    end

    # mkxp-z made a list of all files at the start. true: there are new ones of the game, and it knows them now.
    def new_media?
      return false unless @media_written
      @media_written = false
      System.reload_cache
      true
    end

    # A variable's name as Windows knows it, which takes any case. When it names a folder, that is there afterwards.
    def variable(name)
      known = name.to_s.upcase
      windows(PLACES[known]) if PLACES.key?(known)
      PLACES.key?(known) || known == "USERNAME" ? known : name
    end

    # A folder that stands for one of Windows. It and those that games expect in it are made when a game asks for it.
    def windows(name)
      ["Documents", "My Documents", "Saved Games", "Desktop", "Windows/Fonts", name].each do |folder|
        make(File.join(SAVES, "Windows", folder))
      end
      File.join(SAVES, "Windows", name).chomp("/")
    end

    # Let mkxp-z look for pictures, sounds and data in the save folder first. The folders it has are relative to the
    # start folder, so they have to be added again with their full paths.
    def mount
      archive = CFG["execName"] + ["", ".rgssad", ".rgss2a", ".rgss3a"][CFG["rgssVersion"].to_i]
      known = CFG["patches"].to_a + (File.file?(File.join(START, archive)) ? [archive] : []) + ["."] + CFG["RTP"].to_a
      known.uniq.each { |path| System.unmount(path, false) }
      System.mount(HERE, nil, false)
      known.uniq.each { |path| System.mount(File.expand_path(path, START), nil, false) }
      System.reload_cache
    end
  end

  $:.map! { |path| File.expand_path(path, START) }
  $: << GAME unless $:.include?(GAME)
  # A sound font that the game brings is read from the current folder. VX Ace would do that later, from the wrong one.
  Audio.setup_midi if defined?(Audio) && CFG["midiSoundFont"].to_s =~ /\A[^\/]/
  begin
    make(SAVES)
    Dir.chdir(SAVES)
    raise Errno::EACCES, SAVES unless WRITABLE.call(".")
  rescue SystemCallError => e
    System.puts("[game-transfer] error: the save folder can't be used: #{e.message}")
    message = SETTINGS["unreachable"] || "The folder with this game's saves can't be used: {}"
    message = message.sub("{}") { SAVES }
    Kernel.respond_to?(:msgbox) ? Kernel.msgbox(message) : Kernel.print(message)
    exit
  end
  HERE = File.absolute_path(".")                          # the save folder itself, when SAVES is a link to it
  ROOTS = [HERE, Dir.pwd, SAVES, GAME].uniq
  remember
  mount
end

module System
  class << self
    def data_directory(*)
      GameTransfer::SAVES + "/"
    end
  end
end

# ---- Ruby's file functions ------------------------------------------------------------------------------------------
# Games extend such functions, too, nearly always with alias. After a prepend an alias leads back to itself ("stack
# level too deep"), so here the old function gets another name, as in the games' own scripts. And none of these calls
# another one that a game can extend: the game may have made that one from this one.
class File
  alias_method :game_transfer_initialize, :initialize

  def initialize(name, *rest, **options)
    options = GameTransfer.options(rest, options)
    mode = rest[0] || options[:mode] || options[:flags]
    path, writes = GameTransfer.opening(name, mode), GameTransfer.writes?(mode)
    options = writes ? GameTransfer.unchanged(mode, options) : GameTransfer.lines(path, mode, options)
    game_transfer_initialize(path, *rest, **options)
  end

  class << self
    %w[delete rename truncate].each { |name| alias_method "game_transfer_#{name}", name }

    def delete(*names)
      names.each do |name|
        path = GameTransfer.text(name)
        inner = path && GameTransfer.inner(path)
        next game_transfer_delete(path || name) unless inner
        here = GameTransfer.mine(inner)
        game_transfer_delete(here) if !GameTransfer.own(inner) || GameTransfer::EXIST.call(here)
        GameTransfer.forget(inner)
      end
      names.size
    end
    alias_method :unlink, :delete

    def rename(old, new)
      path = GameTransfer.text(old)
      inner = path && GameTransfer.inner(path)
      game_transfer_rename(inner ? GameTransfer.writing(old, true) : path || old, GameTransfer.writing(new))
      GameTransfer.forget(inner) if inner
      0
    end

    def truncate(name, size)
      game_transfer_truncate(GameTransfer.writing(name, true), size)
    end
  end
end

class File::Stat
  alias_method :game_transfer_initialize, :initialize

  def initialize(name)
    game_transfer_initialize(GameTransfer.reading(name))
  end
end

[File, FileTest].each do |place|
  class << place
    %w[exist? exists? file? directory? readable? size size? zero? empty? mtime atime ctime birthtime stat lstat
       ftype].each do |name|
      next unless method_defined?(name)
      before = "game_transfer_#{name}"
      alias_method before, name
      define_method(name) { |path, *rest| __send__(before, GameTransfer.reading(path), *rest) }
    end
    alias_method :game_transfer_writable?, :writable?

    def writable?(path)
      found = GameTransfer.reading(path)
      inside = String === found && found.start_with?(GameTransfer::GAME + "/")
      inside ? GameTransfer::EXIST.call(found) : game_transfer_writable?(found)
    end
  end
end

class << IO
  %w[read binread readlines foreach].each do |name|
    before = "game_transfer_#{name}"
    alias_method before, name
    define_method(name) do |path, *rest, **options, &block|
      path, options = GameTransfer.reading(path), GameTransfer.options(rest, options)
      options = GameTransfer.lines(path, options[:mode], options) if name != "binread"
      options.empty? ? __send__(before, path, *rest, &block) : __send__(before, path, *rest, **options, &block)
    end
  end

  %w[write binwrite].each do |name|
    before = "game_transfer_#{name}"
    alias_method before, name
    define_method(name) do |path, data, *rest, **options|
      options = GameTransfer.options(rest, options)
      keep = !rest[0].nil? || options[:mode].to_s =~ /a|\+/
      options = GameTransfer.unchanged(options[:mode], options) if name == "write"
      __send__(before, GameTransfer.writing(path, keep), data, *rest, **options)
    end
  end
  %w[copy_stream sysopen].each { |name| alias_method "game_transfer_#{name}", name }

  def copy_stream(from, to, *rest)
    game_transfer_copy_stream(GameTransfer.reading(from), GameTransfer.writing(to), *rest)
  end

  def sysopen(name, *rest)
    game_transfer_sysopen(GameTransfer.opening(name, rest[0]), *rest)
  end
end

if defined?(Zlib)  # the engine loads it
  { Zlib::GzipReader => :reading, Zlib::GzipWriter => :writing }.each do |place, path|
    class << place; alias_method :game_transfer_open, :open end
    place.define_singleton_method(:open) do |name, *rest, **options, &block|
      options = GameTransfer.options(rest, options)
      game_transfer_open(GameTransfer.__send__(path, name), *rest, **options, &block)
    end
  end
end

# A folder that a game opens is a list of what was in both folders at that moment.
class Dir
  %w[initialize each].each { |name| alias_method "game_transfer_#{name}", name }

  def initialize(name, **options)
    game_transfer_initialize(GameTransfer.reading(name), **options)
    @game_transfer_names, @game_transfer_at = GameTransfer.names(name) || [], 0
    game_transfer_each { |entry| @game_transfer_names << entry } if @game_transfer_names.empty?  # somewhere else
  end

  def each(&block)
    return to_enum(:each) unless block
    @game_transfer_at = @game_transfer_names.size
    @game_transfer_names.each(&block)
    self
  end

  def each_child(&block)
    return to_enum(:each_child) unless block
    (@game_transfer_names - [".", ".."]).each(&block)
    self
  end

  def children
    @game_transfer_names - [".", ".."]
  end

  def read
    @game_transfer_at += 1
    @game_transfer_names[@game_transfer_at - 1]
  end

  def tell
    @game_transfer_at
  end
  alias_method :pos, :tell

  def seek(place)
    @game_transfer_at = place
    self
  end
  alias_method :pos=, :seek

  def rewind
    @game_transfer_at = 0
    self
  end

  class << self
    %w[entries empty? mkdir chdir rmdir].each { |name| alias_method "game_transfer_#{name}", name }

    def open(name, **options)
      folder = GameTransfer::OPEN.call(name, **options)
      return folder unless block_given?
      begin
        yield folder
      ensure
        folder.close
      end
    end

    def glob(patterns, *rest, **options, &block)
      options = GameTransfer.options(rest, options)
      found = GameTransfer.find(patterns, options[:flags] || rest[0], options)
      return found unless block
      found.each(&block)
      nil
    end

    def [](*patterns, **options)
      options = GameTransfer.options(patterns, options)
      GameTransfer.find(patterns.flatten, 0, options)
    end

    def entries(name, *)
      GameTransfer.entries(name)
    end

    def children(name, *)
      GameTransfer.entries(name) - [".", ".."]
    end

    def foreach(name, *, &block)
      return to_enum(:foreach, name) unless block
      GameTransfer.entries(name).each(&block)
      nil
    end

    def each_child(name, *, &block)
      return to_enum(:each_child, name) unless block
      (GameTransfer.entries(name) - [".", ".."]).each(&block)
      nil
    end

    %w[exist? exists?].each do |name|
      define_method(name) { |path| GameTransfer::FOLDER.call(GameTransfer.reading(path)) } if method_defined?(name)
    end

    def empty?(name)
      found = GameTransfer.names(name)
      found ? (found - [".", ".."]).empty? : game_transfer_empty?(GameTransfer.text(name) || name)
    end

    def mkdir(name, *rest)
      game_transfer_mkdir(GameTransfer.writing(name), *rest)
    end

    def chdir(*args, &block)
      args.empty? ? game_transfer_chdir(&block) : game_transfer_chdir(GameTransfer.folder(args[0]), &block)
    end

    def rmdir(path)
      inner = GameTransfer.text(path) && GameTransfer.inner(GameTransfer.text(path))
      return game_transfer_rmdir(path) unless inner
      here = GameTransfer.mine(inner)
      game_transfer_rmdir(here) if !GameTransfer.own(inner) || GameTransfer::EXIST.call(here)
      GameTransfer.forget(inner)
      0
    end
    alias_method :delete, :rmdir
    alias_method :unlink, :rmdir
  end
end

# ---- RPG Maker's functions, and loading scripts from files -----------------------------------------------------------
module Kernel
  alias_method :game_transfer_load_data, :load_data
  alias_method :game_transfer_save_data, :save_data
  alias_method :game_transfer_load, :load
  alias_method :game_transfer_require, :require

  def load_data(name, *rest)
    GameTransfer.data(name) { |path| game_transfer_load_data(path, *rest) }
  end

  def save_data(object, name)
    game_transfer_save_data(object, GameTransfer.writing(name))
  end

  def load(name, *rest)
    game_transfer_load(GameTransfer.reading(name), *rest)
  end

  def require(name)
    game_transfer_require(name)
  rescue LoadError
    raise unless String === name && name =~ /\A\.\.?[\/\\]/
    game_transfer_require(File.join(GameTransfer::GAME, name.tr("\\", "/")))
  end

  module_function :load_data, :save_data, :load, :require, :game_transfer_load_data, :game_transfer_save_data,
                  :game_transfer_load, :game_transfer_require
end

class Bitmap
  alias_method :game_transfer_initialize, :initialize

  def initialize(*args)
    return game_transfer_initialize(*args) unless args.size == 1
    GameTransfer.media(args[0]) { |path| game_transfer_initialize(path) }
  end
end

if defined?(Audio)
  class << Audio
    %w[bgm bgs me se].select { |kind| method_defined?("#{kind}_play") }.each do |kind|
      alias_method "game_transfer_#{kind}_play", "#{kind}_play"

      define_method("#{kind}_play") do |name, *rest|
        rest[2] = 0 if rest.size > 2 && rest[2].nil?  # the place where the music begins. RPG Maker takes nil, too.
        GameTransfer.media(name) { |path| __send__("game_transfer_#{kind}_play", path, *rest) }
      end
    end
  end
end

if defined?(Graphics) && Graphics.respond_to?(:play_movie)
  class << Graphics
    alias_method :game_transfer_play_movie, :play_movie

    def play_movie(name, *rest)
      name = GameTransfer.video(name)
      name && GameTransfer.media(name) { |path| game_transfer_play_movie(path, *rest) }
    end
  end
end

# When a game stops with an error, mkxp-z names the script in the first line of the list below. For a file that isn't
# there that would be this script, as if Game Transfer were to blame. On Windows it is the game's own, so it is here,
# too. Our lines come after it: the log still has them.
class Exception
  alias_method :game_transfer_backtrace, :backtrace

  def backtrace
    lines = game_transfer_backtrace
    ours = lines ? lines.take_while { |line| line.start_with?(GameTransfer::SCRIPTS, "<internal:") } : []
    ours.empty? || ours.size == lines.size ? lines : lines.drop(ours.size) + ours
  end
end

# Windows tells programs who the user is and where to keep files. These games join the texts without looking, so without
# them they would stop with an error; with them such files get into the save folder, too.
# The variables are really set, so every function of ENV knows them.
GameTransfer::PLACES.each { |name, place| ENV[name] = File.join(GameTransfer::SAVES, "Windows", place).chomp("/") }
ENV["USERNAME"] = "Player"  # not that of the Mac's user: it gets into pictures and videos of the game

class << ENV
  %w[[] fetch has_key? key? include? member? values_at to_h to_hash].each do |name|
    alias_method "game_transfer_#{name}", name
  end

  %w[[] fetch has_key? key? include? member?].each do |name|
    define_method(name) do |variable, *rest, &block|
      value = __send__("game_transfer_#{name}", GameTransfer.variable(variable), *rest, &block)
      String === value ? GameTransfer.utf8(value) : value
    end
  end

  def values_at(*names)
    names = names.map { |name| GameTransfer.variable(name) }
    game_transfer_values_at(*names).map { |value| value && GameTransfer.utf8(value) }
  end

  def to_hash
    GameTransfer::PLACES.each_key { |name| GameTransfer.variable(name) }
    game_transfer_to_hash.transform_values { |value| GameTransfer.utf8(value) }
  end

  def to_h(&block)
    GameTransfer::PLACES.each_key { |name| GameTransfer.variable(name) }
    all = game_transfer_to_h.transform_values { |value| GameTransfer.utf8(value) }
    block ? all.to_h(&block) : all
  end
end
