// Game Transfer: runs at the start of every page of a converted RPG Maker MV/MZ or NW.js game, before the game's own
// scripts ("inject_js_start" in package.json). The game's files stay as they are. See docs/rpgmaker-mv-mz.md.
//
// 1. Saves: they go to the save folder named in package.json ("game-transfer": {"saves": "~/..."}), not into the app.
// 2. Speed: some MV versions and plugins make one step per screen refresh and expect 60 of them in a second. On a
//    120 Hz display they would run twice as fast.
// 3. In a test start ($GAME_TRANSFER_TEST) it reports to stdout how far the game got and makes one picture of it. In
//    one without a window ("quiet") it also keeps the game from showing up in another way.
(function () {
    'use strict';
    if (typeof nw !== 'object' || typeof require !== 'function' || typeof process !== 'object') {
        return;
    }
    var fs = require('fs'), path = require('path'), os = require('os');
    var settings = nw.App.manifest['game-transfer'] || {}, testing = !!process.env.GAME_TRANSFER_TEST;
    var saves = settings.saves.replace(/^~(?=\/)/, os.homedir()), files = null;

    function report(text) {
        if (testing) {
            process.stdout.write('[game-transfer] ' + String(text).replace(/\s+/g, ' ').slice(0, 600) + '\n');
        }
    }

    // ---- the save folder -----------------------------------------------------------------------------------------
    try {
        files = require(path.join(nw.__dirname, 'game-transfer', 'files.js'));
        files.install(nw.__dirname, settings.main, saves, settings.original);
    } catch (e) {
        report('error The save folder could not be set up: ' + (e && e.stack || e));
    }
    try {
        fs.mkdirSync(saves, {recursive: true});
        fs.readdirSync(saves);
    } catch (e) {
        window.addEventListener('load', function () {
            var place = saves;
            try {
                place = fs.readlinkSync(saves);
            } catch (e2) {}
            window.alert(settings.lost + '\n\n' + place);
        });
    }

    // ---- what Windows has and a Mac doesn't -----------------------------------------------------------------------
    var env = {
        APPDATA: saves, LOCALAPPDATA: saves, PROGRAMDATA: saves, USERNAME: process.env.USER, USERPROFILE: os.homedir(),
        TEMP: os.tmpdir(), TMP: os.tmpdir()
    };
    Object.keys(env).forEach(function (name) {  // plugins put saves there, or greet the player by name
        process.env[name] = process.env[name] || env[name];
    });
    try {
        var menu = new nw.Menu({type: 'menubar'}), rpgMaker = settings.engine !== 'nwjs';
        menu.createMacBuiltin(nw.App.manifest.window.title, {hideEdit: rpgMaker, hideWindow: rpgMaker});  // as MV does
        nw.Window.get().menu = menu;  // else "Quit Game" in MV, "Quit nwjs" in others
    } catch (e) {
        report('no menu: ' + e);
    }

    function inside(folder, file) {
        return file === folder || file.indexOf(folder + '/') === 0;
    }

    // StorageManager's folder as the engine and plugins ask for it. A plugin may have changed the function to another
    // folder below the game's (one per player, for example): that stays, inside the save folder.
    function redirect(manager, name) {
        var original = manager[name];
        if (typeof original !== 'function' || original.gameTransfer) {
            return;
        }
        manager[name] = function () {
            var place = null;
            try {
                place = path.resolve(original.apply(this, arguments));
                place = files.own(place) || place;
            } catch (e) {}  // such as a folder that only Windows has
            return (place && inside(saves, place) ? place : saves) + '/';
        };
        manager[name].gameTransfer = true;
    }

    // ---- as soon as a script of the game has run ------------------------------------------------------------------
    var watched = false;

    function prepare() {
        var manager = window.StorageManager, input = window.Input;
        if (manager) {
            redirect(manager, 'localFileDirectoryPath');  // MV
            redirect(manager, 'fileDirectoryPath');       // MZ
            if (manager.canMakeWwwSaveDirectory) {  // some MV versions try it out by making a folder in the game
                manager.canMakeWwwSaveDirectory = function () { return true; };
            }
        }
        // MZ stops with "Please move the Game.app to a different folder" below /private/var, because saves would get
        // lost there. macOS has its temporary folders there, and starts apps from the internet there. Our saves don't.
        if (typeof Main === 'function' && Main.prototype.isPathRandomized) {
            Main.prototype.isPathRandomized = function () { return false; };
        }
        if (input && typeof input.update === 'function' && !watched) {
            watched = true;
            watchSpeed(input);
        }
    }

    // Which games run too fast can't be told from a version number, because plugins change it. So count the steps: the
    // engine reads the keys and the mouse once in each, and a plugin may have replaced one of these functions. Newer
    // versions go by the clock and make 60 in a second on every display.
    function watchSpeed(input) {
        var steps = [0, 0], since = performance.now(), fast = 0;
        [input, window.TouchInput].forEach(function (device, i) {
            var update = device && device.update;
            if (typeof update === 'function') {
                device.update = function () {
                    steps[i] += 1;
                    return update.apply(this, arguments);
                };
            }
        });
        var timer = setInterval(function () {
            var now = performance.now(), speed = Math.max(steps[0], steps[1]) * 1000 / (now - since);
            steps = [0, 0];
            since = now;
            fast = speed > 66 ? fast + 1 : 0;
            if (fast === 2) {
                clearInterval(timer);
                limitTo60();
                report('speed ' + Math.round(speed) + ' steps per second, limited to 60');
            }
        }, 1000);
    }

    function limitTo60() {
        var request = window.requestAnimationFrame.bind(window), cancel = window.cancelAnimationFrame.bind(window);
        var due = 0, last = 0, again = {};
        window.requestAnimationFrame = function (callback) {
            var id = request(function wait(time) {
                if (time !== last && time < due - 2) {  // too early: look again at the next refresh
                    again[id] = request(wait);
                    return;
                }
                if (time !== last) {
                    last = time;
                    due = Math.max(due + 1000 / 60, time);
                }
                delete again[id];
                callback(time);
            });
            return id;
        };
        window.cancelAnimationFrame = function (id) {
            cancel(again[id] || id);
            delete again[id];
        };
    }

    document.addEventListener('load', function (event) {  // after each script, before the next one runs
        if (event.target && event.target.tagName === 'SCRIPT') {
            prepare();
        }
    }, true);
    window.addEventListener('load', prepare);

    // The game may have an "inject_js_start" of its own, whose place in package.json we took. As the content of a
    // <script> it runs like there: before the page's scripts, and what it declares is there for all of them.
    function runTheGamesOwn() {
        if (typeof settings.start !== 'string') {
            return;
        }
        try {
            var script = document.createElement('script');
            script.textContent = fs.readFileSync(path.join(nw.__dirname, settings.start), 'utf8');
            document.documentElement.appendChild(script);
            script.remove();
        } catch (e) {
            report('script error ' + settings.start + ': ' + e);
        }
    }

    // ---- the test start -------------------------------------------------------------------------------------------
    if (!testing) {
        runTheGamesOwn();
        return;
    }

    // Without a window: the browser runs in a mode in which none gets on the screen. This is for what that mode leaves
    // open: things that bring the program into the Dock, the menu bar or to the front, take keys away from other
    // programs or wait for an answer that nobody can give.
    function keepQuiet() {
        var win = nw.Window.get(), open = nw.Window.open;

        function replace(thing, name, value) {
            try {
                Object.defineProperty(thing, name, {value: value, writable: true, configurable: true});
            } catch (e) {
                report('not replaced: ' + name + ', ' + e);
            }
        }
        ['setShowInTaskbar', 'enterKioskMode', 'toggleKioskMode'].forEach(function (name) {
            replace(Object.getPrototypeOf(win), name, function () {});
        });
        replace(win, 'isKioskMode', false);
        replace(nw.Window, 'open', function () {
            var args = Array.from(arguments);
            if (args[1] && typeof args[1] === 'object') {
                args[1] = Object.assign({}, args[1], {show_in_taskbar: true});  // false would do more than nothing
            }
            return open.apply(nw.Window, args);
        });
        replace(nw, 'Tray', class extends require('events') { remove() {} });
        replace(nw.Shortcut, 'registerGlobalHotKey', function () {});  // nw.App's calls this one
        replace(window, 'Notification', class extends EventTarget {
            static get permission() { return 'denied'; }
            static requestPermission() { return Promise.resolve('denied'); }
            close() {}
        });
        [['alert'], ['confirm', true], ['prompt', '']].forEach(function (box) {
            replace(window, box[0], function (text, answer) {
                report('message: ' + text);
                return box[0] === 'prompt' && answer !== undefined ? String(answer) : box[1];
            });
        });
    }
    if (process.env.GAME_TRANSFER_TEST === 'quiet') {
        keepQuiet();
    }
    var scene = '', failed = '', timer = null, picture = path.join(os.homedir(), 'game-transfer-picture');

    // The first second may be black (fading in, still loading): the picture with the most in it is kept, also when a
    // game has several windows, in which this script runs as well.
    function takePictures() {
        timer = timer || setInterval(function () {
            nw.Window.get().capturePage(function (data) {
                var kept = fs.statSync(picture + '.png', {throwIfNoEntry: false});
                if (!kept || data.length > kept.size) {
                    fs.writeFileSync(picture + '.part', data);  // the test may end while this is written
                    fs.renameSync(picture + '.part', picture + '.png');
                    report('picture of ' + data.length + ' bytes');
                }
            }, {format: 'png', datatype: 'buffer'});
        }, 1000);
    }

    function look() {
        var scenes = window.SceneManager, now = scenes && scenes._scene;
        var started = now && (now.isStarted ? now.isStarted() : scenes._sceneStarted !== false);  // MZ, MV
        var name = started && now.constructor ? now.constructor.name : '';
        var box = document.getElementById('ErrorPrinter') || document.getElementById('errorPrinter');
        if (name && name !== scene) {
            scene = name;
            report('scene ' + name);
            if (name !== 'Scene_Boot') {
                takePictures();
            }
        }
        var text = box ? box.innerText || box.textContent : '';
        if (text && text !== failed) {
            failed = text;
            report('error ' + text);
        }
    }
    window.addEventListener('error', function (event) {
        if (event.message) {
            report('script error ' + event.message + ' (' + event.filename + ':' + event.lineno + ')');
        }
    });
    window.addEventListener('load', function () {
        report('page ' + location.pathname);
        setInterval(look, 100);
        // Other games have no scenes to wait for. In one of RPG Maker a window without them is a second one.
        if (settings.engine === 'nwjs') {
            takePictures();
        }
    });
    runTheGamesOwn();
})();
