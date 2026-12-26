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
# - A file of the game that is changed is copied first. One that is deleted is not looked at any more, which is noted in
#   the save folder (DELETED), so that a deleted save doesn't come back at the next start.
module GameTransfer
  SETTINGS = CFG["gameTransfer"] || {}
  START = Dir.pwd                                         # where mkxp-z found mkxp.json
  GAME = File.expand_path(SETTINGS["game"] || START)      # the game's own files
  SAVES = File.expand_path(SETTINGS["saves"] || System.data_directory).chomp("/")
  MEDIA = /\.(png|jpe?g|bmp|gif|ogg|oga|mp3|wav|flac|midi?)\z/i
  DELETED = ".game-transfer-deleted"

  # Ruby's own functions, as they were before this file changed them
  EXIST, FOLDER, WRITABLE = File.method(:exist?), File.method(:directory?), File.method(:writable?)
  MKDIR, GLOB, COPY, TIME = Dir.method(:mkdir), Dir.method(:glob), IO.method(:copy_stream), File.method(:mtime)

  @gone = {}         # files of the game that aren't there any more, as far as the game knows
  @media_written = false
  (SETTINGS["hidden"] || []).each { |name| @gone[name.downcase] = true }  # saves: Game Transfer has copied them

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
      @gone[inner.downcase]
    end

    def forget(inner)
      return unless own(inner)
      File.open(File.join(HERE, DELETED), "ab") { |file| file.write("#{date(inner)} #{inner}\n") }
      @gone[inner.downcase] = true
    end

    # What was deleted before. A file that has another date since then came with a new version of the game.
    def remember
      note = File.join(HERE, DELETED)
      return unless EXIST.call(note)
      File.binread(note).force_encoding(Encoding::UTF_8).each_line do |line|
        date, inner = line.chomp.split(" ", 2)
        @gone[inner.downcase] = true if inner && own(inner) && date(inner) == date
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

    # The path to use for opening a file with this mode: "rb", "a+", File::WRONLY | File::CREAT, ...
    def opening(given, mode)
      if Integer === mode
        return reading(given) if mode & (File::WRONLY | File::RDWR | File::CREAT | File::APPEND | File::TRUNC) == 0
        return writing(given, mode & File::TRUNC == 0)
      end
      letters = mode.to_s[/\A[^:]*/]
      return reading(given) unless letters =~ /[wa+]/
      writing(given, letters !~ /w/)
    end

    # A folder to go into: made in the save folder when only the game has it.
    def folder(given)
      path = text(given)
      inner = path && inner(path)
      return path || given unless inner
      make(mine(inner)) if own(inner) && FOLDER.call(own(inner))
      mine(inner)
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
          known = seen[name.downcase] || (folder != mine(inner) && gone?(inner == "." ? name : File.join(inner, name)))
          found << name unless known
          seen[name.downcase] = true
        end
      end
      found
    end

    def glob(pattern, flags, base, sort)
      options = sort ? {} : { :sort => false }
      pattern = utf8(pattern.to_s)
      # Windows doesn't tell a from A in names
      loose = pattern.gsub(/\\.|\[[^\]]*\]|[A-Za-z]/) { |c| c.size == 1 ? "[#{c.downcase}#{c.upcase}]" : c }
      if pattern.start_with?("/")
        root = ROOTS.find { |r| pattern.start_with?(r + "/") }
        return GLOB.call(pattern, flags, **options) unless root
        return glob(pattern[root.size + 1..-1], flags, root, sort).map { |name| File.join(root, name) }
      end
      inner = inner(text(base) || ".")
      return GLOB.call(loose, flags, :base => base, **options) unless inner
      found = GLOB.call(loose, flags, :base => mine(inner), **options)
      seen = {}
      found.each { |name| seen[name.downcase] = true }
      original = own(inner)
      more = original ? GLOB.call(loose, flags, :base => original, **options) : []
      more = more.reject { |name| seen[name.downcase] || gone?(inner == "." ? name : File.join(inner, name)) }
      sort ? (found + more).sort : found + more
    end

    # For pictures, which mkxp-z looks up by itself: it only knows paths within the game's folder.
    def picture(given)
      path = text(given)
      path && path.start_with?("/") && inner(path) || given
    end

    # load_data, for a block that lets mkxp-z read a path within the game's folder.
    def data(given)
      path = text(given)
      inner = path && inner(path)
      return Marshal.load(File.binread(path || given)) unless inner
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
class File
  prepend(Module.new do
    def initialize(name, *rest, **options)
      super(GameTransfer.opening(name, rest[0] || options[:mode] || options[:flags]), *rest, **options)
    end
  end)

  singleton_class.prepend(Module.new do
    def delete(*names)
      names.each do |name|
        path = GameTransfer.text(name)
        inner = path && GameTransfer.inner(path)
        next super(path || name) unless inner
        original = GameTransfer.own(inner)
        super(GameTransfer.mine(inner)) if !original || GameTransfer::EXIST.call(GameTransfer.mine(inner))
        GameTransfer.forget(inner)
      end
      names.size
    end

    def unlink(*names)
      delete(*names)
    end

    def rename(old, new)
      path = GameTransfer.text(old)
      inner = path && GameTransfer.inner(path)
      super(inner ? GameTransfer.writing(old, true) : path || old, GameTransfer.writing(new))
      GameTransfer.forget(inner) if inner
      0
    end

    def truncate(name, size)
      super(GameTransfer.writing(name, true), size)
    end
  end)
end

[File, FileTest].each do |place|
  known = %w[exist? exists? file? directory? readable? size size? zero? empty? mtime atime ctime birthtime stat lstat
             ftype].select { |name| place.respond_to?(name) }
  place.singleton_class.prepend(Module.new do
    known.each { |name| define_method(name) { |path, *rest| super(GameTransfer.reading(path), *rest) } }

    def writable?(path)
      found = GameTransfer.reading(path)
      String === found && found.start_with?(GameTransfer::GAME + "/") ? GameTransfer::EXIST.call(found) : super(found)
    end
  end)
end

class IO
  singleton_class.prepend(Module.new do
    %w[read binread readlines foreach].each do |name|
      define_method(name) do |path, *rest, **options, &block|
        path = GameTransfer.reading(path)
        options.empty? ? super(path, *rest, &block) : super(path, *rest, **options, &block)
      end
    end

    %w[write binwrite].each do |name|
      define_method(name) do |path, data, *rest, **options|
        keep = !rest[0].nil? || options[:mode].to_s =~ /a|\+/
        super(GameTransfer.writing(path, keep), data, *rest, **options)
      end
    end

    def copy_stream(from, to, *rest)
      super(GameTransfer.reading(from), GameTransfer.writing(to), *rest)
    end
  end)
end

class Dir
  prepend(Module.new do
    def initialize(name, **options)
      super(GameTransfer.reading(name), **options)
    end
  end)

  singleton_class.prepend(Module.new do
    def open(name, **options, &block)
      super(GameTransfer.reading(name), **options, &block)
    end

    def glob(patterns, flags = 0, base: nil, sort: true, **options, &block)
      flags = options[:flags] || flags
      found = (Array === patterns ? patterns : [patterns]).map { |p| GameTransfer.glob(p, flags, base, sort) }.flatten(1)
      return found unless block
      found.each(&block)
      nil
    end

    def [](*patterns, base: nil, sort: true)
      glob(patterns.flatten, 0, :base => base, :sort => sort)
    end

    def entries(name, **options)
      GameTransfer.names(name) || super(GameTransfer.text(name) || name, **options)
    end

    def children(name, **options)
      entries(name, **options) - [".", ".."]
    end

    def foreach(name, **options, &block)
      return to_enum(:foreach, name, **options) unless block
      entries(name, **options).each(&block)
      nil
    end

    def each_child(name, **options, &block)
      return to_enum(:each_child, name, **options) unless block
      children(name, **options).each(&block)
      nil
    end

    %w[exist? exists?].each do |name|
      define_method(name) { |path| GameTransfer::FOLDER.call(GameTransfer.reading(path)) } if Dir.respond_to?(name)
    end

    def empty?(name)
      found = GameTransfer.names(name)
      found ? (found - [".", ".."]).empty? : super(GameTransfer.text(name) || name)
    end

    def mkdir(name, *rest)
      super(GameTransfer.writing(name), *rest)
    end

    def chdir(*args, &block)
      args.empty? ? super(&block) : super(GameTransfer.folder(args[0]), &block)
    end

    %w[rmdir delete unlink].each do |name|
      define_method(name) do |path|
        inner = GameTransfer.text(path) && GameTransfer.inner(GameTransfer.text(path))
        next super(path) unless inner
        original = GameTransfer.own(inner)
        super(GameTransfer.mine(inner)) if !original || GameTransfer::EXIST.call(GameTransfer.mine(inner))
        GameTransfer.forget(inner)
        0
      end
    end
  end)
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
  prepend(Module.new do
    def initialize(*args)
      args[0] = GameTransfer.picture(args[0]) if args.size == 1
      super(*args)
    rescue Errno::ENOENT
      raise unless GameTransfer.new_media?
      super(*args)
    end
  end)
end

# Windows tells programs where to keep their files. These games join the texts without looking, so without them they
# would stop with an error; with them such files get into the save folder, too.
ENV.singleton_class.prepend(Module.new do
  %w[[] fetch].each do |name|
    define_method(name) do |*args, &block|
      value = super(*args, &block)
      String === value ? GameTransfer.utf8(value) : value
    end
  end
end)
if $RGSS_SCRIPTS.to_a.any? { |script| script[3].to_s =~ /APPDATA|USERPROFILE/ }
  home = File.join(GameTransfer::SAVES, "Windows")
  { "USERPROFILE" => home, "APPDATA" => home + "/AppData/Roaming", "LOCALAPPDATA" => home + "/AppData/Local" }
    .each do |name, folder|
      ENV[name] ||= folder
      GameTransfer.make(folder)
    end
end
