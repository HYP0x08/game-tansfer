// Places to loop between, for looping sounds that drop out at every repeat (gameport/sound_loops.py).
//
// A sound made from an MP3 file starts with about 50 ms of silence, which MP3 needs for itself, and ends with up to
// 30 ms more. A game that loops one is silent for that long at each repeat, on Windows as on the Mac: in NatsunoAto
// nearly all the ambience of the house (a fan every 5.5 seconds, the washing machine every 20) breaks up that way.
// FMOD, the sound engine inside Unity's player, can loop between two places in a sound and takes them from the sound's
// file, so nothing has to be encoded again, and a sound played once still plays whole.
//
//   soundloops [--part i/n] <UnityPlayer.dylib> <file>...
//       For each sound in the files (Unity's .resource files: FSB5 sounds one after the other) with such a gap, one
//       line of JSON: {"file", "offset", "size", "seconds", "gap_ms", "start", "end", "jump"}. start and end are the
//       first and the last sample of the loop, at the sound's usual level, where the two ends go on into each other as
//       smoothly as possible. jump: the wave's bend there, compared with its sharpest elsewhere. The last line has the
//       number of sounds looked at: {"sounds", "unreadable"}. --part: only every n-th sound from the i-th on (from 0).
//   soundloops --check <UnityPlayer.dylib> <file> <offset>...
//       Plays each sound over the end of its loop as the player would (unpacked, compressed and streamed) and
//       compares what comes out, sample by sample: {"file", "offset", "ok", "start", "end"}.
//
// The FMOD that does it is the player's own (its functions are exported), so every format and version the player reads
// is read here. It mixes into memory: no sound device is opened. Exit codes: 0, 2 for a player that can't be used, 64.
// Build: zsh converter/helpers/build_soundloops.sh
#include <dlfcn.h>
#include <fcntl.h>
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

// ---- FMOD Ex 4.44, as far as it is used here ----------------------------------------------------------------------
enum { NO_SOUND_BY_HAND = 4 };        // FMOD_OUTPUTTYPE_NOSOUND_NRT: mixes when it is told to
enum { STREAM_FROM_UPDATE = 1 };      // FMOD_INIT: no thread of its own fills the streams
enum { PCM_SAMPLES = 2, PCM16 = 2 };  // FMOD_TIMEUNIT_PCM, FMOD_SOUND_FORMAT_PCM16
enum { PCM_FLOAT = 5 };
enum {                                // FMOD_MODE
    LOOP = 2, FLAT = 8, SOFTWARE = 0x40, STREAM = 0x80, UNPACKED = 0x100, COMPRESSED = 0x200, MEMORY = 0x800,
    OPEN_ONLY = 0x2000, EXACT_LENGTH = 0x4000,
};
typedef struct {
    int size;  // of this struct
    unsigned length;
    char rest[208];
} sound_info;
typedef struct {
    char name[32];
    unsigned version;
    int channels;
    void *create, *release, *reset;
    int (*read)(void *state, float *in, float *out, unsigned samples, int in_channels, int out_channels);
    void *rest[8];
} dsp_info;

static struct {
    int (*create)(void **system), (*close)(void *), (*output)(void *, int), (*init)(void *, int, unsigned, void *);
    int (*update)(void *);
    int (*format)(void *, int rate, int format, int channels, int input_channels, int resampler);
    int (*buffer)(void *, unsigned samples, int buffers);
    int (*sound)(void *, const char *, unsigned mode, sound_info *, void **);
    int (*play)(void *, int channel, void *sound, int paused, void **);
    int (*dsp)(void *, dsp_info *, void **), (*add_dsp)(void *, void *, void **);
    int (*sub_sound)(void *, int, void **), (*length)(void *, unsigned *, unsigned unit), (*release)(void *);
    int (*sound_format)(void *, int *type, int *format, int *channels, int *bits);
    int (*defaults)(void *, float *rate, float *, float *, int *);
    int (*read)(void *, void *, unsigned, unsigned *), (*seek)(void *, unsigned), (*mode)(void *, unsigned);
    int (*loop)(void *, unsigned *start, unsigned unit, unsigned *end, unsigned end_unit);
    int (*place)(void *, unsigned, unsigned unit), (*pause)(void *, int), (*stop)(void *);
} fm;

static bool load_fmod(const char *player) {
    void *lib = dlopen(player, RTLD_NOW | RTLD_LOCAL);
    if (!lib) return fprintf(stderr, "%s\n", dlerror()), false;
    const struct {
        void *to;
        const char *name;
    } names[] = {{&fm.create, "System_Create"}, {&fm.close, "System_Release"},
                 {&fm.output, "System_SetOutput"}, {&fm.init, "System_Init"},
                 {&fm.update, "System_Update"}, {&fm.format, "System_SetSoftwareFormat"},
                 {&fm.buffer, "System_SetDSPBufferSize"}, {&fm.sound, "System_CreateSound"},
                 {&fm.play, "System_PlaySound"}, {&fm.dsp, "System_CreateDSP"}, {&fm.add_dsp, "System_AddDSP"},
                 {&fm.sub_sound, "Sound_GetSubSound"}, {&fm.length, "Sound_GetLength"},
                 {&fm.release, "Sound_Release"}, {&fm.sound_format, "Sound_GetFormat"},
                 {&fm.defaults, "Sound_GetDefaults"}, {&fm.read, "Sound_ReadData"}, {&fm.seek, "Sound_SeekData"},
                 {&fm.mode, "Sound_SetMode"}, {&fm.loop, "Sound_GetLoopPoints"},
                 {&fm.place, "Channel_SetPosition"}, {&fm.pause, "Channel_SetPaused"}, {&fm.stop, "Channel_Stop"}};
    for (size_t i = 0; i < sizeof names / sizeof *names; i++) {
        char name[64];
        snprintf(name, sizeof name, "FMOD_%s", names[i].name);
        if (!(*(void **)names[i].to = dlsym(lib, name))) return fprintf(stderr, "%s has no %s\n", player, name), false;
    }
    return true;
}

static void *new_system(int rate, int channels) {
    void *system = NULL;
    if (fm.create(&system)) return NULL;
    if (!fm.output(system, NO_SOUND_BY_HAND) &&
        (!rate || (!fm.format(system, rate, PCM_FLOAT, channels, 0, 0) && !fm.buffer(system, 512, 4))) &&
        !fm.init(system, 8, STREAM_FROM_UPDATE, NULL))
        return system;
    fm.close(system);
    return NULL;
}

// ---- sounds in a file ---------------------------------------------------------------------------------------------
typedef struct {
    const uint8_t *file;
    size_t size;
} mapped;

static mapped map_file(const char *path) {
    int fd = open(path, O_RDONLY);
    struct stat st;
    mapped m = {NULL, 0};
    if (fd >= 0 && !fstat(fd, &st) && st.st_size > 0) {
        void *p = mmap(NULL, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
        if (p != MAP_FAILED) m = (mapped){p, st.st_size};
    }
    if (fd >= 0) close(fd);
    return m;
}

static uint32_t u32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }

// The size of the FSB5 file at p with one sound in it, or 0: "FSB5", version 1, sounds, size of their headers, of their
// names and of the data, format, 32 more bytes.
static size_t sound_size(const uint8_t *p, size_t left) {
    if (left < 68 || memcmp(p, "FSB5\1\0\0\0\1\0\0\0", 12)) return 0;
    uint64_t size = 60ull + u32(p + 12) + u32(p + 16) + u32(p + 20);
    return u32(p + 12) >= 8 && u32(p + 12) < 1 << 24 && u32(p + 24) < 64 && size <= left ? size : 0;
}

static bool has_loop(const uint8_t *p) {  // the sound's header: 8 bytes, then chunks if the lowest bit is set
    const uint8_t *end = p + 60 + u32(p + 12), *c = p + 68;
    for (bool more = p[60] & 1; more && c + 4 <= end;) {
        uint32_t head = u32(c);
        if (head >> 25 == 3) return true;
        more = head & 1, c += 4 + (head >> 1 & 0xffffff);
    }
    return false;
}

typedef struct {
    void *file, *sound;  // the FSB5 file and the sound in it
    unsigned samples;
    int channels, rate;
} opened;

static bool open_sound(void *system, const uint8_t *p, size_t size, unsigned mode, opened *o) {
    sound_info info = {sizeof info, (unsigned)size, {0}};
    *o = (opened){0};
    if (fm.sound(system, (const char *)p, mode | MEMORY | SOFTWARE | FLAT, &info, &o->file)) return false;
    int type, format, bits, priority;
    float rate, volume, pan;
    if (fm.sub_sound(o->file, 0, &o->sound) || fm.length(o->sound, &o->samples, PCM_SAMPLES) ||
        fm.sound_format(o->sound, &type, &format, &o->channels, &bits) || !o->samples || o->channels < 1 ||
        o->channels > 2 || (format != PCM16 && mode & OPEN_ONLY) ||
        fm.defaults(o->sound, &rate, &volume, &pan, &priority) || rate < 8000 || rate > 96000) {
        fm.release(o->file);
        return false;
    }
    o->rate = (int)rate;
    return true;
}

// Samples from..from + n as floats, one after the other per channel pair; what can't be read is false.
static bool read_samples(const opened *o, unsigned from, unsigned n, float *out) {
    unsigned bytes = n * o->channels * 2, got = 0;
    int16_t *pcm = malloc(bytes);
    bool ok = pcm && !fm.seek(o->sound, from) && !fm.read(o->sound, pcm, bytes, &got) && got == bytes;
    for (unsigned i = 0; ok && i < n * o->channels; i++) out[i] = pcm[i] / 32768.f;
    free(pcm);
    return ok;
}

// ---- finding the gap ------------------------------------------------------------------------------------------------
static double level(const float *x, int channels, long from, long n) {  // dB
    double sum = 1e-14 * n * channels;
    for (long i = from * channels; i < (from + n) * channels; i++) sum += (double)x[i] * x[i];
    return 10 * log10(sum / (n * channels));
}

static int by_value(const void *a, const void *b) {
    return (*(double *)a > *(double *)b) - (*(double *)a < *(double *)b);
}

// The usual level from..to: the median of 10 ms steps.
static double usual_level(const float *x, int channels, long from, long to, long step) {
    double l[512];
    int n = 0;
    for (long i = from; i + step <= to && n < 512; i += step) l[n++] = level(x, channels, i, step);
    qsort(l, n, sizeof *l, by_value);
    return n ? l[n / 2] : -140;
}

typedef struct {
    long head, tail;    // silent samples at each end
    long start, end;    // where the sound has its usual level: the first such sample, and the last
} edges;

#define QUIET 20.0  // dB under the usual level: silence, beside it

// The gap at a repeat, from the first and the last part of the sound (each `n` samples long).
static bool find_edges(const float *first, const float *last, int channels, long n, int rate, long samples, edges *e) {
    long ms = rate / 1000, step = 10 * ms;
    double lf = usual_level(first, channels, 100 * ms, n, step);
    double ll = usual_level(last, channels, 0, n - 100 * ms, step);
    if (lf < -65 || ll < -65 || fabs(lf - ll) > 12) return false;
    long w = 2 * ms, h = 0, t = 0;
    while (h + w <= n && level(first, channels, h, w) < lf - QUIET) h += w;
    while (t + w <= n && level(last, channels, n - t - w, w) < ll - QUIET) t += w;
    if (h + t < 10 * ms || h + t > 250 * ms) return false;
    long s = h, z = t;
    while (s + step <= n && level(first, channels, s, step) < lf - 6) s += ms;
    while (z + step <= n && level(last, channels, n - z - step, step) < ll - 6) z += ms;
    bool sudden = s - h < 40 * ms || z - t < 40 * ms;  // else it's meant to swell and fade
    if (!sudden || s - h > 300 * ms || z - t > 300 * ms) return false;
    *e = (edges){h, t, s, samples - z - 1};
    return true;
}

// A sound with pauses of its own (a clock, a heart, a voice) isn't broken up by one more: any 25 ms well under the
// usual level of the second around them.
static bool has_pauses(const float *x, int channels, const edges *e, int rate) {
    long w = rate / 40, step = w / 3;
    for (long i = e->start; i + w <= e->end; i += step) {
        long from = i - rate / 2 > e->start ? i - rate / 2 : e->start, to = from + rate < e->end ? from + rate : e->end;
        if (level(x, channels, i, w) < usual_level(x, channels, from, to, rate / 100) - 12) return true;
    }
    return false;
}

// ---- choosing the places --------------------------------------------------------------------------------------------
typedef struct {
    long start, end;
    double jump;
} loop;

static double bend_at(const float *a, const float *b, const float *c, int channels) {  // three samples in a row
    double most = 0;
    for (int i = 0; i < channels; i++) most = fmax(most, fabs((double)a[i] - 2 * b[i] + c[i]));
    return most;
}

// The start within 60 ms after e->start and the end within 60 ms before e->end where
// - the wave goes on over the join with no sharper bend than it has elsewhere: a sharper one is a click;
// - what follows the end is like what follows the start, and what comes before them too: over 5 ms each way, for sounds
//   with a tone, whose waves must go on in step, and over a third of a millisecond, for hissing ones, where nothing
//   longer is alike;
// - the sound isn't in a quiet moment, and little is cut off, for music.
static loop best_loop(const float *x, int channels, const edges *e, int rate) {
    long range = rate * 60 / 1000, wide = rate / 200, narrow = rate / 3000, first = e->start + wide;
    long last = e->end - wide;  // the loop's end + 1 is at most this
    double energy = 1e-12, usual = 1e-9, best = 1e30;
#define AT(i) (x + (i) * channels)
    for (long i = last - rate / 4; i < last; i++) {
        for (int c = 0; c < channels; c++) energy += (double)AT(i)[c] * AT(i)[c] / (rate / 4);
        usual = fmax(usual, bend_at(AT(i - 1), AT(i), AT(i + 1), channels));
    }
    loop l = {first, last - 1, 0};
    long n = range + 2 * wide + 2;
    double *sums = malloc(3 * n * sizeof *sums), *after = sums + n, *before = after + n;  // energy up to a sample ...
    after[0] = before[0] = 0;
    for (long i = 0; i + 1 < n; i++) {  // ... from first - wide and from last - range - wide on
        double a = 0, b = 0;
        for (int c = 0; c < channels; c++) {
            a += (double)AT(first - wide + i)[c] * AT(first - wide + i)[c];
            b += (double)AT(last - range - wide + i)[c] * AT(last - range - wide + i)[c];
        }
        after[i + 1] = after[i] + a, before[i + 1] = before[i] + b;
    }
    for (long lag = last - first; lag > last - first - 2 * range; lag--) {  // the loop's length
        // the start and the end + 1, which is start + lag, in their ranges
        long lo = last - range - lag > first ? last - range - lag : first;
        long hi = last - lag < first + range ? last - lag : first + range;
        sums[0] = 0;  // of the squared differences between the wave and itself `lag` later, from lo - wide on
        for (long i = 0, a = lo - wide; a <= hi + wide; i++, a++) {
            double d = 0;
            for (int c = 0; c < channels; c++) d += ((double)AT(a)[c] - AT(a + lag)[c]) * (AT(a)[c] - AT(a + lag)[c]);
            sums[i + 1] = sums[i] + d;
        }
        for (long s = lo; s <= hi; s++) {
            long i = s - lo + wide, end = s + lag - 1, a = s - first, b = s + lag - (last - range);
            double here = after[a + 2 * wide + 1] - after[a] + before[b + 2 * wide + 1] - before[b] + 1e-12;
            double score = (sums[i + wide + 1] - sums[i - wide]) / here +
                           (sums[i + narrow + 1] - sums[i - narrow]) / (2 * narrow + 1) / (2 * energy) +
                           0.25 * fmax(0, energy * (2 * wide + 1) / here - 1) +
                           0.15 * (last - first - lag) / (2 * range);
            if (score >= best) continue;
            double jump = fmax(bend_at(AT(end - 1), AT(end), AT(s), channels),
                               bend_at(AT(end), AT(s), AT(s + 1), channels)) / usual;
            score += 4 * fmax(0, jump - 0.5);
            if (score < best) best = score, l = (loop){s, end, jump};
        }
    }
    free(sums);
    return l;
}

// 1: worth it, *l has the places; 0: nothing to do; -1: can't be read.
static int look_at(void *system, const uint8_t *p, size_t size, loop *l, double *gap_ms, double *seconds) {
    opened o;
    if (!open_sound(system, p, size, STREAM | OPEN_ONLY | EXACT_LENGTH, &o)) return -1;
    int result = 0;
    long n = o.samples / 2 < (unsigned)o.rate ? o.samples / 2 : o.rate;  // up to a second of each end
    float *x = NULL, *ends = NULL;
    edges e;
    if (o.samples >= (unsigned)o.rate) {
        ends = malloc(2 * n * o.channels * sizeof *ends);
        if (!read_samples(&o, 0, n, ends) || !read_samples(&o, o.samples - n, n, ends + n * o.channels)) result = -1;
        else if (find_edges(ends, ends + n * o.channels, o.channels, n, o.rate, o.samples, &e) &&
                 e.end - e.start > o.rate / 2) {
            x = malloc((size_t)o.samples * o.channels * sizeof *x);
            if (!read_samples(&o, 0, o.samples, x)) result = -1;
            else if (!has_pauses(x, o.channels, &e, o.rate)) {
                *l = best_loop(x, o.channels, &e, o.rate);
                *gap_ms = (e.head + e.tail) * 1e3 / o.rate, *seconds = (double)o.samples / o.rate;
                result = 1;
            }
        }
    }
    free(x), free(ends);
    fm.release(o.file);
    return result;
}

// ---- playing it ----------------------------------------------------------------------------------------------------
static float heard[1 << 17];
static unsigned heard_samples;
static int listen(void *state, float *in, float *out, unsigned samples, int in_channels, int out_channels) {
    (void)state, (void)out_channels;
    memcpy(out, in, sizeof *in * samples * in_channels);
    for (unsigned i = 0; i < samples && heard_samples < sizeof heard / sizeof *heard / 2; i++, heard_samples++)
        for (int c = 0; c < 2; c++) heard[2 * heard_samples + c] = in[i * in_channels + (c < in_channels ? c : 0)];
    return 0;
}

// Plays from a quarter of a second before the loop's end to as long after it, and looks for the samples it should be.
static bool plays_on(const uint8_t *p, size_t size, unsigned mode, const float *x, const opened *o, unsigned start,
                     unsigned end) {
    void *system = new_system(o->rate, 2), *channel, *dsp;
    dsp_info info = {.name = "listen", .version = 1, .read = listen};
    opened played;
    if (!system) return false;
    if (!open_sound(system, p, size, mode | LOOP, &played)) return fm.close(system), false;
    unsigned lead = o->rate / 4, from = end > lead ? end - lead : 0, wanted = 2 * lead;
    unsigned a = 0, b = 0;
    bool ok = !fm.loop(played.sound, &a, PCM_SAMPLES, &b, PCM_SAMPLES) && a == start && b == end &&
              !fm.mode(played.sound, LOOP) && !fm.dsp(system, &info, &dsp) && !fm.add_dsp(system, dsp, NULL) &&
              !fm.play(system, -1, played.sound, 1, &channel) && !fm.place(channel, from, PCM_SAMPLES) &&
              !fm.pause(channel, 0);
    heard_samples = 0;
    for (int i = 0; ok && heard_samples < wanted + 4096 && i < 1000; i++) ok = !fm.update(system);
    if (ok) {
        ok = false;
        for (unsigned delay = 0; !ok && delay <= 4096 && heard_samples >= wanted + delay; delay++) {
            ok = true;
            for (unsigned i = 0; ok && i < wanted; i++) {
                unsigned at = from + i <= end ? from + i : start + (from + i - end - 1) % (end - start + 1);
                for (int c = 0; ok && c < 2; c++)
                    ok = fabsf(heard[2 * (i + delay) + c] - x[at * o->channels + (c < o->channels ? c : 0)]) < 1e-3f;
            }
        }
    }
    fm.release(played.file);
    fm.close(system);  // there can be 16 at most
    return ok;
}

static bool check(void *system, const uint8_t *p, size_t size, unsigned *start, unsigned *end) {
    opened o;
    if (!open_sound(system, p, size, STREAM | OPEN_ONLY | EXACT_LENGTH, &o)) return false;
    float *x = malloc((size_t)o.samples * o.channels * sizeof *x);
    bool ok = !fm.loop(o.sound, start, PCM_SAMPLES, end, PCM_SAMPLES) && *start < *end && *end < o.samples &&
              read_samples(&o, 0, o.samples, x);
    const unsigned modes[] = {UNPACKED, COMPRESSED, STREAM};
    for (int i = 0; ok && i < 3; i++) ok = plays_on(p, size, modes[i], x, &o, *start, *end);
    free(x);
    fm.release(o.file);
    return ok;
}

static void json_text(const char *s) {
    putchar('"');
    for (; *s; s++)
        if (*s == '"' || *s == '\\') printf("\\%c", *s);
        else if ((unsigned char)*s < 32) printf("\\u%04x", *s);
        else putchar(*s);
    putchar('"');
}

int main(int argc, char **argv) {
    bool checking = argc > 1 && !strcmp(argv[1], "--check");
    argv += checking, argc -= checking;
    int part = 0, parts = 1;
    bool bad = argc > 2 && !strcmp(argv[1], "--part") && !checking;
    if (bad) {
        bad = sscanf(argv[2], "%d/%d", &part, &parts) != 2 || part < 0 || part >= parts;
        argv += 2, argc -= 2;
    }
    if (bad || argc < 3 + checking) {
        fprintf(stderr, "usage: soundloops [--part i/n] <UnityPlayer.dylib> <file>...\n"
                        "       soundloops --check <UnityPlayer.dylib> <file> <offset>...\n");
        return 64;
    }
    void *system = load_fmod(argv[1]) ? new_system(0, 0) : NULL;
    if (!system) return fprintf(stderr, "Unity's sound engine can't be used from %s\n", argv[1]), 2;
    if (checking) {
        mapped m = map_file(argv[2]);
        for (int i = 3; i < argc; i++) {
            size_t at = strtoull(argv[i], NULL, 10), size = at < m.size ? sound_size(m.file + at, m.size - at) : 0;
            unsigned start = 0, end = 0;
            bool ok = size && check(system, m.file + at, size, &start, &end);
            printf("{\"file\": "), json_text(argv[2]);
            printf(", \"offset\": %zu, \"ok\": %s, \"start\": %u, \"end\": %u}\n", at, ok ? "true" : "false", start,
                   end);
        }
        return 0;
    }
    int sounds = 0, unreadable = 0, number = 0;
    for (int i = 2; i < argc; i++) {
        mapped m = map_file(argv[i]);
        const uint8_t *p = m.file, *end = m.file + m.size;
        while (p && (p = memmem(p, end - p, "FSB5", 4))) {
            size_t size = sound_size(p, end - p);
            if (!size) {
                p += 4;
                continue;
            }
            if (number++ % parts != part) {
                p += size;
                continue;
            }
            sounds++;
            loop l;
            double gap_ms, seconds;
            int found = has_loop(p) ? 0 : look_at(system, p, size, &l, &gap_ms, &seconds);
            if (found < 0) unreadable++;
            if (found > 0) {
                printf("{\"file\": "), json_text(argv[i]);
                printf(", \"offset\": %zu, \"size\": %zu, \"seconds\": %.3f, \"gap_ms\": %.1f, \"start\": %ld, "
                       "\"end\": %ld, \"jump\": %.2f}\n", (size_t)(p - m.file), size, seconds, gap_ms, l.start, l.end,
                       l.jump);
                fflush(stdout);
            }
            p += size;
        }
        if (m.file) munmap((void *)m.file, m.size);
    }
    printf("{\"sounds\": %d, \"unreadable\": %d}\n", sounds, unreadable);
    return 0;
}
