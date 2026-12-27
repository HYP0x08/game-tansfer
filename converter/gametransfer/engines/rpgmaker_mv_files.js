// Game Transfer: sends everything an NW.js game writes into its own folder to the save folder instead.
//
// On Windows these games keep their saves next to themselves. A Mac app is signed and must not change, and the folder
// of a game that is played without converting belongs to the user. So Node's file functions get their paths changed:
//
//   <game>/www/save/file1.rpgsave, <game>/save/...   ->  <save folder>/file1.rpgsave
//   anything else the game writes into its folder    ->  <save folder>/Other files/<same path>
//
// Reading looks there first and then in the game itself. Paths outside of the game stay as they are, only backslashes
// become slashes. This holds for the engine and for its plugins, however they put the path together
// (process.mainModule.filename, the page's address, the current folder, the program's folder, a module's own folder,
// backslashes). It runs in Node's context, once per process. See docs/rpgmaker-mv-mz.md.
'use strict';
var fs = require('fs'), path = require('path');

var OTHER = 'Other files';

// What a function does with its path arguments: r reads, w writes a new file, k changes a file and keeps what is in it,
// d removes, - is not a path.
var PLANS = {
    access: 'r', exists: 'r', lstat: 'r', opendir: 'r', readdir: 'r', readFile: 'r', readlink: 'r', realpath: 'r',
    stat: 'r', statfs: 'r', unwatchFile: 'r', watch: 'r', watchFile: 'r',
    mkdir: 'w', mkdtemp: 'w', symlink: '-w', writeFile: 'w', copyFile: 'rw', cp: 'rw', link: 'rw',
    appendFile: 'k', chmod: 'k', chown: 'k', lchown: 'k', lutimes: 'k', truncate: 'k', utimes: 'k', open: 'k',
    rename: 'dw', rm: 'd', rmdir: 'd', unlink: 'd'
};
// Without a callback these did their work in the Node.js of old games. Today they throw an error and do nothing.
var CALLBACK = /^(mkdir|writeFile|appendFile|copyFile|rename|rmdir|unlink|chmod|truncate|utimes)$/;
var plain = {
    exists: fs.existsSync, mkdir: fs.mkdirSync, copy: fs.copyFileSync, chmod: fs.chmodSync, stat: fs.statSync,
    list: fs.readdirSync
};

// One form of a path. The system gives some with が as one character and some with two; Windows games use backslashes.
function plainPath(place) {
    return path.resolve(place.replace(/\\/g, '/')).normalize('NFC');
}

// The part of `file` below `folder`: '' for the folder itself, null when it is somewhere else.
function below(folder, file) {
    return file === folder ? '' : file.indexOf(folder + '/') === 0 ? file.slice(folder.length + 1) : null;
}

// game: the game's folder. page: its first page ("www/index.html"). saves: the save folder. original: the Windows
// game's folder when `game` only has links to it. Node gives a module's folder without links, so its paths lead there.
function makeFinder(game, page, saves, original) {
    var web = path.posix.dirname(page).replace(/^\.\/?/, '');
    var saveFolders = (web ? [web + '/save', 'save'] : ['save']).map(function (name) { return name.toLowerCase(); });
    var places = [game, path.dirname(process.execPath)];  // on Windows the game is where the running program is
    [game, original].forEach(function (folder) {
        if (folder && plain.exists(folder)) {
            places.push(folder, fs.realpathSync(folder));
        }
    });
    places = places.map(plainPath);

    // Where the game may write this path (own) and where it came with the game (shipped), or null for other paths.
    return function find(place) {
        if (place && typeof place === 'object' && place.protocol === 'file:') {
            place = decodeURIComponent(place.pathname);
        } else if (Buffer.isBuffer(place)) {
            place = place.toString();
        }
        if (typeof place !== 'string') {
            return null;
        }
        var full = plainPath(place), saved = below(plainPath(saves), full), part = null;
        // %APPDATA% + "\\Game\\1.dat": without a change, a Mac makes one file of it that has this whole name
        var windows = place.indexOf('\\') >= 0;
        if (saved !== null) {
            return windows ? {own: path.join(saves, saved), shipped: null} : null;
        }
        for (var i = 0; i < places.length && part === null; i++) {
            part = below(places[i], full);
        }
        if (part === null) {
            if (plain.exists('/' + full.split('/')[1])) {
                return windows ? {own: full, shipped: null} : null;
            }
            part = full.slice(1);  // "/save/", "/www/data/": old MV versions make these of the page's address
        }
        for (var j = 0; j < saveFolders.length; j++) {
            if (below(saveFolders[j], part.toLowerCase()) !== null) {
                return {own: path.join(saves, part.slice(saveFolders[j].length)), shipped: null};
            }
        }
        return {own: path.join(saves, OTHER, part), shipped: path.join(game, part)};
    };
}

function isFile(file) {
    try {
        return plain.stat(file).isFile();
    } catch (e) {
        return false;
    }
}

// The path to use for one argument. `how` is a letter of PLANS.
function choose(found, how) {
    var written = plain.exists(found.own), shipped = found.shipped !== null && plain.exists(found.shipped);
    if (how === 'r' || how === 'd') {
        return shipped && !written ? found.shipped : found.own;
    }
    var folder = path.dirname(found.own);
    if (found.shipped !== null && !plain.exists(folder) && plain.exists(path.dirname(found.shipped))) {
        plain.mkdir(folder, {recursive: true});
    }
    if (how === 'k' && shipped && !written && isFile(found.shipped)) {
        plain.copy(found.shipped, found.own);
        plain.chmod(found.own, 420);  // 0644: the game's file may be read-only
    }
    return found.own;
}

function onlyReads(flags) {
    var c = fs.constants;
    return flags === undefined || flags === null || typeof flags === 'function' || flags === 'r' || flags === 'rs' ||
        flags === 'sr' || typeof flags === 'number' && !(flags & (c.O_WRONLY | c.O_RDWR | c.O_CREAT | c.O_TRUNC));
}

function keeps(options) {
    var flag = options && typeof options === 'object' ? options.flag || options.flags : '';
    return /^a|\+/.test(String(flag || ''));
}

// Folders exist in both places: list what the game brought and what it wrote.
function listBoth(found, options) {
    options = typeof options === 'function' ? undefined : options;
    var mine = plain.list(found.own, options), names = mine.map(function (e) { return String(e.name || e); });
    return mine.concat(plain.list(found.shipped, options).filter(function (entry) {
        return names.indexOf(String(entry.name || entry)) < 0;
    }));
}

// Old versions of Node.js wrote numbers, lists and all the rest as text; today only text and bytes are allowed.
function asWritten(data) {
    return typeof data === 'string' || ArrayBuffer.isView(data) ? data : String(data);
}

function isFunction(thing) {
    return typeof thing === 'function';
}

function wrap(home, name, style, find) {
    var suffix = style === 'sync' ? 'Sync' : '', original = home[name + suffix], plan = PLANS[name];
    if (typeof original !== 'function') {
        return;
    }
    function changed() {
        var args = Array.prototype.slice.call(arguments), call = original;
        if (style !== 'promise' && (name === 'writeFile' || name === 'appendFile')) {
            args[1] = asWritten(args[1]);
        }
        if (style === 'callback' && CALLBACK.test(name) && !args.some(isFunction)) {
            while (args[args.length - 1] === undefined || args[args.length - 1] === null) {
                args.pop();
            }
            args.push(function () {});
        }
        for (var i = 0; i < plan.length; i++) {
            var how = plan[i], found = how === '-' ? null : find(args[i]);
            if (!found) {
                continue;
            }
            if (name === 'open' && onlyReads(args[1])) {
                how = 'r';
            } else if (name === 'writeFile' && keeps(args[2])) {
                how = 'k';
            }
            if (name === 'readdir' && found.shipped && plain.exists(found.own) && plain.exists(found.shipped)) {
                var all = listBoth(found, args[1]), answer = args[args.length - 1];
                return style === 'sync' ? all : style === 'promise' ? Promise.resolve(all) :
                    process.nextTick(function () { answer(null, all); });
            }
            if (name === 'link') {
                call = home['copyFile' + suffix];  // two names for one file would let the game change its own files
            }
            args[i] = choose(found, how);
            if (how === 'd' && args[i] === found.shipped) {  // it can't be taken out of the game: act as if
                call = home[(name === 'rename' ? 'copyFile' : 'stat') + suffix];
                args = name === 'rename' ? args : [args[0]].concat(style === 'callback' ? [args[args.length - 1]] : []);
            }
        }
        return call.apply(this, args);
    }
    Object.getOwnPropertyNames(original).concat(Object.getOwnPropertySymbols(original)).forEach(function (key) {
        if (key !== 'prototype') {
            Object.defineProperty(changed, key, Object.getOwnPropertyDescriptor(original, key));
        }
    });
    home[name + suffix] = changed;
}

var finder = null;

exports.install = function (game, page, saves, original) {
    if (finder) {
        return;
    }
    finder = makeFinder(game, page, saves, original);
    Object.keys(PLANS).forEach(function (name) {
        wrap(fs, name, 'sync', finder);
        wrap(fs, name, 'callback', finder);
        if (fs.promises) {
            wrap(fs.promises, name, 'promise', finder);
        }
    });
    if (require('module').syncBuiltinESMExports) {
        require('module').syncBuiltinESMExports();
    }
};

// Where the game may write `place`, or null when that is outside of the game.
exports.own = function (place) {
    var found = finder && finder(place);
    return found ? found.own : null;
};
