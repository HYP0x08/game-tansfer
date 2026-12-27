# encoding: utf-8
# Game Transfer: only for the test start of a converted game ($GAME_TRANSFER_TEST is set); does nothing otherwise.
#
# - "[game-transfer] running": the game's scripts update the screen, and there is something on it (or nothing came for
#   20 seconds; some games begin with a black screen).
# - A picture of what the game draws, in the test's home folder.
# - Message boxes are printed instead of shown: nobody is there to close them, and the game would wait forever.
if ENV["GAME_TRANSFER_TEST"]
  module GameTransfer
    module Test
      PICTURE = File.join(ENV["HOME"], "game-transfer-picture.png")
      PATIENCE = 20
      @started = @running = nil
      @next = @pictures = 0

      class << self
        def say(text)
          $stderr.puts("[game-transfer] #{text.to_s.scrub.gsub(/\s+/, ' ')[0, 500]}")
          $stderr.flush
        end

        def now
          Process.clock_gettime(Process::CLOCK_MONOTONIC)
        end

        def colours(screen)
          points = (0...24).to_a.product((0...32).to_a)
          points.map do |row, column|
            colour = screen.get_pixel(column * (screen.width - 1) / 31, row * (screen.height - 1) / 23)
            [colour.red.to_i, colour.green.to_i, colour.blue.to_i]
          end.uniq.size
        end

        def frame
          unless @started
            @started = now
            say("first frame")
          end
          return if @pictures >= 4 || now < @next
          screen = Graphics.snap_to_bitmap
          full = colours(screen) > 2
          late = now - @started > PATIENCE
          if full || (late && !@running)
            screen.to_file(PICTURE)
            @pictures += 1
            say("running#{full ? '' : ', but the screen is still empty'}") unless @running
            @running = true
          end
          @next = now + (@running ? 1.5 : 0.5)
        ensure
          screen.dispose if screen
        end
      end
    end
  end

  class << Graphics  # not with prepend: most games extend this one with alias (see saves.rb)
    alias_method :game_transfer_update, :update

    def update(*args)
      game_transfer_update(*args)
    ensure
      GameTransfer::Test.frame
    end
  end

  boxes = defined?(RGSS_VERSION) ? { :msgbox => :to_s, :msgbox_p => :inspect } : { :print => :to_s, :p => :inspect }
  boxes.each do |name, as_text|
    show = proc do |*texts|
      GameTransfer::Test.say("message: #{texts.map(&as_text).join(' ')}")
      nil
    end
    Kernel.send(:define_method, name, &show)
    Kernel.send(:private, name)
    Kernel.define_singleton_method(name, &show)
  end
end
