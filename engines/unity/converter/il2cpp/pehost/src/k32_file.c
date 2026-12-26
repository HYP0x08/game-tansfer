// Files, directories, directory listing, standard handles and the console.
#include "pehost.h"

#include <copyfile.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <fnmatch.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>

#define GENERIC_READ 0x80000000u
#define GENERIC_WRITE 0x40000000u
#define GENERIC_ALL 0x10000000u
#define FILE_READ_DATA 0x1
#define FILE_WRITE_DATA 0x2
#define FILE_APPEND_DATA 0x4
#define CREATE_NEW 1
#define CREATE_ALWAYS 2
#define OPEN_EXISTING 3
#define OPEN_ALWAYS 4
#define TRUNCATE_EXISTING 5
#define FILE_FLAG_DELETE_ON_CLOSE 0x04000000u
#define FILE_ATTRIBUTE_READONLY 0x1
#define FILE_ATTRIBUTE_HIDDEN 0x2
#define FILE_ATTRIBUTE_DIRECTORY 0x10
#define FILE_ATTRIBUTE_ARCHIVE 0x20
#define FILE_ATTRIBUTE_NORMAL 0x80
#define FILE_ATTRIBUTE_REPARSE_POINT 0x400
#define INVALID_FILE_ATTRIBUTES 0xffffffffu
#define FILE_TYPE_UNKNOWN 0
#define FILE_TYPE_DISK 1
#define FILE_TYPE_CHAR 2
#define FILE_TYPE_PIPE 3

typedef struct {
    ph_handle h;
    int fd;
    bool std;  // a standard handle: never closes its fd
    char *path;
    bool delete_on_close;
    // NtQueryDirectoryFile on a directory handle: where the listing is, its pattern, an entry that did not fit the
    // last buffer, and whether any entry was returned since the listing started
    DIR *dir;
    char *pattern, *pending;
    bool listed;
} file;

static void file_close(ph_handle *h) {
    file *f = (file *)h;
    if (f->dir) closedir(f->dir);
    free(f->pattern), free(f->pending);
    if (!f->std) close(f->fd);
    if (f->delete_on_close && f->path) unlink(f->path);
    free(f->path);
    free(f);
}

static HANDLE file_handle(int fd, const char *path, bool std) {
    file *f = calloc(1, sizeof *f);
    f->h.kind = H_FILE;
    f->h.close = file_close;
    f->fd = fd;
    f->std = std;
    f->path = path ? strdup(path) : NULL;
    return ph_handle_new(&f->h);
}

static HANDLE std_handles[3];

void ph_files_init(void) {
    for (int i = 0; i < 3; i++) std_handles[i] = file_handle(i, NULL, true);
}

int ph_file_fd(HANDLE h) {
    file *f = (file *)ph_handle_get(h, H_FILE);
    return f ? f->fd : -1;
}

static BOOL fail_errno(void) {
    ph_set_last_error(ph_errno_to_win(errno));
    return FALSE;
}

// ENOENT for a missing parent directory is ERROR_PATH_NOT_FOUND on Windows.
static void set_not_found(const char *path) {
    char *dir = strdup(path), *slash = strrchr(dir, '/');
    struct stat st;
    if (slash && slash != dir) *slash = 0;
    ph_set_last_error((slash && slash != dir && stat(dir, &st)) ? ERROR_PATH_NOT_FOUND : ERROR_FILE_NOT_FOUND);
    free(dir);
}

void ph_filetime_from_timespec(uint64_t *ft, long sec, long nsec) {
    *ft = ((uint64_t)sec + 11644473600ull) * 10000000ull + (uint64_t)nsec / 100;
}

static DWORD attributes_of(const char *path, const struct stat *st) {
    DWORD a = 0;
    if (S_ISDIR(st->st_mode)) a |= FILE_ATTRIBUTE_DIRECTORY;
    if (S_ISLNK(st->st_mode)) a |= FILE_ATTRIBUTE_REPARSE_POINT;
    if (!(st->st_mode & S_IWUSR)) a |= FILE_ATTRIBUTE_READONLY;
    const char *base = strrchr(path, '/');
    base = base ? base + 1 : path;
    if (base[0] == '.' && strcmp(base, ".") && strcmp(base, "..")) a |= FILE_ATTRIBUTE_HIDDEN;
    if (!a) a = S_ISREG(st->st_mode) ? FILE_ATTRIBUTE_ARCHIVE : FILE_ATTRIBUTE_NORMAL;
    return a;
}

static void put_ft(uint8_t *at, struct timespec ts) {
    uint64_t ft;
    ph_filetime_from_timespec(&ft, ts.tv_sec, ts.tv_nsec);
    memcpy(at, &ft, 8);
}

// A listed entry's stat: what a link points to, since the converter links the game's own files and folders into
// place (Contents/<name> -> Resources/Data/<name>) and the game must see them as what they stand for; the link
// itself when it points nowhere.
static int entry_stat(const char *path, struct stat *st) { return stat(path, st) && lstat(path, st) ? -1 : 0; }

// ---- open, read, write ---------------------------------------------------------------------------------------------
WIN("KERNEL32.dll", HANDLE, CreateFileW, LPCWSTR name, DWORD access, DWORD share, void *sa, DWORD disposition,
    DWORD flags, HANDLE templ) {
    (void)share, (void)sa, (void)templ;
    char *path = ph_win_to_mac_path(name);
    if (!strcmp(path, "CONOUT$") || !strcmp(path, "CONIN$") || !strcasecmp(path, "NUL")) {
        free(path);
        path = strdup("/dev/null");
    }
    bool rd = access & (GENERIC_READ | GENERIC_ALL | FILE_READ_DATA);
    bool wr = access & (GENERIC_WRITE | GENERIC_ALL | FILE_WRITE_DATA | FILE_APPEND_DATA);
    int oflags = (rd && wr) ? O_RDWR : wr ? O_WRONLY : O_RDONLY;
    switch (disposition) {
    case CREATE_NEW: oflags |= O_CREAT | O_EXCL; break;
    case CREATE_ALWAYS: oflags |= O_CREAT | O_TRUNC; break;
    case OPEN_ALWAYS: oflags |= O_CREAT; break;
    case TRUNCATE_EXISTING: oflags |= O_TRUNC; break;
    }
    if ((oflags & O_ACCMODE) == O_RDONLY && (oflags & O_TRUNC)) oflags = (oflags & ~O_ACCMODE) | O_RDWR;
    struct stat st;
    bool existed = stat(path, &st) == 0;
    int fd = open(path, oflags | O_CLOEXEC, 0666);
    if (fd < 0 && errno == EISDIR) fd = open(path, O_RDONLY | O_CLOEXEC);
    TRACE("CreateFileW(%s, 0x%x, disp %u) -> fd %d", path, access, disposition, fd);
    if (fd < 0) {
        if (errno == ENOENT) set_not_found(path);
        else if (errno == EEXIST) ph_set_last_error(ERROR_FILE_EXISTS);
        else ph_set_last_error(ph_errno_to_win(errno));
        free(path);
        return INVALID_HANDLE_VALUE;
    }
    HANDLE h = file_handle(fd, path, false);
    ((file *)ph_handle_get(h, H_FILE))->delete_on_close = flags & FILE_FLAG_DELETE_ON_CLOSE;
    ph_set_last_error(existed && (disposition == CREATE_ALWAYS || disposition == OPEN_ALWAYS) ? ERROR_ALREADY_EXISTS
                                                                                             : ERROR_SUCCESS);
    free(path);
    return h;
}

typedef struct { uint64_t internal, internal_high; DWORD offset, offset_high; HANDLE event; } OVERLAPPED;

WIN("KERNEL32.dll", BOOL, ReadFile, HANDLE h, void *buf, DWORD n, DWORD *got, OVERLAPPED *ov) {
    int fd = ph_file_fd(h);
    if (fd < 0) return FALSE;
    ssize_t r = ov ? pread(fd, buf, n, (off_t)(((uint64_t)ov->offset_high << 32) | ov->offset)) : read(fd, buf, n);
    if (r < 0) return fail_errno();
    if (got) *got = (DWORD)r;
    if (ov) ov->internal = 0, ov->internal_high = (uint64_t)r;
    return TRUE;
}

WIN("KERNEL32.dll", BOOL, WriteFile, HANDLE h, const void *buf, DWORD n, DWORD *put, OVERLAPPED *ov) {
    int fd = ph_file_fd(h);
    if (fd < 0) return FALSE;
    ssize_t r = ov ? pwrite(fd, buf, n, (off_t)(((uint64_t)ov->offset_high << 32) | ov->offset)) : write(fd, buf, n);
    if (r < 0) return fail_errno();
    if (put) *put = (DWORD)r;
    if (ov) ov->internal = 0, ov->internal_high = (uint64_t)r;
    return TRUE;
}

WIN("KERNEL32.dll", BOOL, GetOverlappedResult, HANDLE h, OVERLAPPED *ov, DWORD *n, BOOL wait) {
    (void)h, (void)wait;
    if (n) *n = (DWORD)ov->internal_high;
    return TRUE;
}

// I/O here is synchronous, so nothing is ever pending to cancel: Windows answers that with ERROR_NOT_FOUND.
WIN("KERNEL32.dll", BOOL, CancelIoEx, HANDLE h, OVERLAPPED *ov) {
    (void)ov;
    if (ph_file_fd(h) < 0) return FALSE;  // ERROR_INVALID_HANDLE
    ph_set_last_error(ERROR_NOT_FOUND);
    return FALSE;
}

// Anonymous pipes: a Mac pipe whose two ends are file handles, so ReadFile and WriteFile use them and GetFileType says
// FILE_TYPE_PIPE. Writing once the read end is closed fails (ERROR_BROKEN_PIPE) instead of raising SIGPIPE. Neither end
// is inherited: no process is ever started from here. The size hint is the Mac's to choose.
WIN("KERNEL32.dll", BOOL, CreatePipe, HANDLE *rd, HANDLE *wr, void *security, DWORD size) {
    (void)security, (void)size;
    int fds[2];
    if (pipe(fds)) return fail_errno();
    for (int i = 0; i < 2; i++) fcntl(fds[i], F_SETFD, FD_CLOEXEC), fcntl(fds[i], F_SETNOSIGPIPE, 1);
    *rd = file_handle(fds[0], NULL, false);
    *wr = file_handle(fds[1], NULL, false);
    return TRUE;
}

WIN("KERNEL32.dll", BOOL, SetFilePointerEx, HANDLE h, int64_t dist, int64_t *newpos, DWORD method) {
    int fd = ph_file_fd(h);
    if (fd < 0) return FALSE;
    off_t r = lseek(fd, dist, method == 0 ? SEEK_SET : method == 1 ? SEEK_CUR : SEEK_END);
    if (r < 0) return fail_errno();
    if (newpos) *newpos = r;
    return TRUE;
}

WIN("KERNEL32.dll", DWORD, SetFilePointer, HANDLE h, LONG lo, LONG *hi, DWORD method) {
    int fd = ph_file_fd(h);
    if (fd < 0) return 0xffffffffu;
    int64_t dist = hi ? (((int64_t)*hi << 32) | (uint32_t)lo) : lo;
    off_t r = lseek(fd, dist, method == 0 ? SEEK_SET : method == 1 ? SEEK_CUR : SEEK_END);
    if (r < 0) { fail_errno(); return 0xffffffffu; }
    if (hi) *hi = (LONG)(r >> 32);
    ph_set_last_error(ERROR_SUCCESS);
    return (DWORD)r;
}

WIN("KERNEL32.dll", BOOL, GetFileSizeEx, HANDLE h, int64_t *size) {
    struct stat st;
    int fd = ph_file_fd(h);
    if (fd < 0) return FALSE;
    if (fstat(fd, &st)) return fail_errno();
    *size = st.st_size;
    return TRUE;
}

WIN("KERNEL32.dll", DWORD, GetFileType, HANDLE h) {
    struct stat st;
    int fd = ph_file_fd(h);
    if (fd < 0 || fstat(fd, &st)) return FILE_TYPE_UNKNOWN;
    ph_set_last_error(ERROR_SUCCESS);
    if (S_ISREG(st.st_mode) || S_ISDIR(st.st_mode)) return FILE_TYPE_DISK;
    if (S_ISCHR(st.st_mode)) return FILE_TYPE_CHAR;
    if (S_ISFIFO(st.st_mode) || S_ISSOCK(st.st_mode)) return FILE_TYPE_PIPE;
    return FILE_TYPE_UNKNOWN;
}

WIN("KERNEL32.dll", BOOL, FlushFileBuffers, HANDLE h) {
    int fd = ph_file_fd(h);
    if (fd < 0) return FALSE;
    fsync(fd);
    return TRUE;
}

WIN("KERNEL32.dll", BOOL, SetEndOfFile, HANDLE h) {
    int fd = ph_file_fd(h);
    if (fd < 0) return FALSE;
    return ftruncate(fd, lseek(fd, 0, SEEK_CUR)) ? fail_errno() : TRUE;
}

WIN("KERNEL32.dll", BOOL, GetFileInformationByHandleEx, HANDLE h, int cls, uint8_t *buf, DWORD size) {
    file *f = (file *)ph_handle_get(h, H_FILE);
    struct stat st;
    if (!f) return FALSE;
    if (fstat(f->fd, &st)) return fail_errno();
    if (cls == 0 && size >= 40) {  // FileBasicInfo
        memset(buf, 0, 40);
        put_ft(buf, st.st_birthtimespec);
        put_ft(buf + 8, st.st_atimespec);
        put_ft(buf + 16, st.st_mtimespec);
        put_ft(buf + 24, st.st_ctimespec);
        DWORD a = attributes_of(f->path ? f->path : "", &st);
        memcpy(buf + 32, &a, 4);
        return TRUE;
    }
    if (cls == 1 && size >= 24) {  // FileStandardInfo
        memset(buf, 0, 24);
        int64_t alloc = st.st_blocks * 512, eof = st.st_size;
        DWORD links = st.st_nlink;
        memcpy(buf, &alloc, 8);
        memcpy(buf + 8, &eof, 8);
        memcpy(buf + 16, &links, 4);
        buf[21] = S_ISDIR(st.st_mode);
        return TRUE;
    }
    ph_log("GetFileInformationByHandleEx: class %d not supported", cls);
    ph_set_last_error(ERROR_NOT_SUPPORTED);
    return FALSE;
}

WIN("KERNEL32.dll", BOOL, SetFileInformationByHandle, HANDLE h, int cls, uint8_t *buf, DWORD size) {
    file *f = (file *)ph_handle_get(h, H_FILE);
    if (!f) return FALSE;
    if (cls == 6 && size >= 8) {  // FileEndOfFileInfo
        int64_t eof;
        memcpy(&eof, buf, 8);
        return ftruncate(f->fd, eof) ? fail_errno() : TRUE;
    }
    if (cls == 4 && size >= 1) {  // FileDispositionInfo
        f->delete_on_close = buf[0];
        return TRUE;
    }
    if (cls == 0) return TRUE;  // FileBasicInfo: times and attributes are not applied
    ph_log("SetFileInformationByHandle: class %d not supported", cls);
    ph_set_last_error(ERROR_NOT_SUPPORTED);
    return FALSE;
}

// ---- paths and attributes ------------------------------------------------------------------------------------------
WIN("KERNEL32.dll", BOOL, GetFileAttributesExW, LPCWSTR name, int level, uint8_t *data) {
    (void)level;
    char *path = ph_win_to_mac_path(name);
    struct stat st;
    if (stat(path, &st)) {
        if (errno == ENOENT) set_not_found(path);
        else ph_set_last_error(ph_errno_to_win(errno));
        free(path);
        return FALSE;
    }
    DWORD a = attributes_of(path, &st), hi = (DWORD)((uint64_t)st.st_size >> 32), lo = (DWORD)st.st_size;
    memcpy(data, &a, 4);
    put_ft(data + 4, st.st_birthtimespec);
    put_ft(data + 12, st.st_atimespec);
    put_ft(data + 20, st.st_mtimespec);
    memcpy(data + 28, &hi, 4);
    memcpy(data + 32, &lo, 4);
    free(path);
    return TRUE;
}

WIN("KERNEL32.dll", DWORD, GetFileAttributesW, LPCWSTR name) {
    char *path = ph_win_to_mac_path(name);
    struct stat st;
    DWORD a = INVALID_FILE_ATTRIBUTES;
    if (stat(path, &st)) set_not_found(path);
    else a = attributes_of(path, &st);
    free(path);
    return a;
}

WIN("KERNEL32.dll", BOOL, SetFileAttributesW, LPCWSTR name, DWORD attrs) {
    char *path = ph_win_to_mac_path(name);
    struct stat st;
    BOOL ok = TRUE;
    if (stat(path, &st)) ok = fail_errno();
    else if (chmod(path, (attrs & FILE_ATTRIBUTE_READONLY) ? (st.st_mode & ~0222) : (st.st_mode | S_IWUSR)))
        ok = fail_errno();
    free(path);
    return ok;
}

#define PATH_OP(call)                                    \
    char *path = ph_win_to_mac_path(name);               \
    BOOL ok = (call) ? fail_errno() : TRUE;              \
    TRACE("%s(%s) -> %d", __func__, path, ok);           \
    free(path);                                          \
    return ok;

WIN("KERNEL32.dll", BOOL, DeleteFileW, LPCWSTR name) { PATH_OP(unlink(path)) }
WIN("KERNEL32.dll", BOOL, RemoveDirectoryW, LPCWSTR name) { PATH_OP(rmdir(path)) }
WIN("KERNEL32.dll", BOOL, CreateDirectoryW, LPCWSTR name, void *sa) {
    (void)sa;
    PATH_OP(mkdir(path, 0777))
}

WIN("KERNEL32.dll", BOOL, MoveFileExW, LPCWSTR from, LPCWSTR to, DWORD flags) {
    char *a = ph_win_to_mac_path(from), *b = ph_win_to_mac_path(to);
    struct stat st;
    BOOL ok;
    if (!(flags & 1) && !stat(b, &st)) { ph_set_last_error(ERROR_ALREADY_EXISTS); ok = FALSE; }
    else ok = rename(a, b) ? fail_errno() : TRUE;
    free(a), free(b);
    return ok;
}

static BOOL copy_file(LPCWSTR from, LPCWSTR to, bool fail_if_exists) {
    char *a = ph_win_to_mac_path(from), *b = ph_win_to_mac_path(to);
    struct stat st;
    BOOL ok;
    if (fail_if_exists && !stat(b, &st)) { ph_set_last_error(ERROR_FILE_EXISTS); ok = FALSE; }
    else ok = copyfile(a, b, NULL, COPYFILE_DATA | COPYFILE_STAT) ? fail_errno() : TRUE;
    free(a), free(b);
    return ok;
}

WIN("KERNEL32.dll", BOOL, CopyFileExW, LPCWSTR from, LPCWSTR to, void *progress, void *data, BOOL *cancel,
    DWORD flags) {
    (void)progress, (void)data, (void)cancel;
    return copy_file(from, to, flags & 1);
}

WIN("KERNEL32.dll", HRESULT, CopyFile2, LPCWSTR from, LPCWSTR to, const DWORD *params) {
    if (copy_file(from, to, params && (params[1] & 1))) return 0;
    return (HRESULT)(0x80070000u | ph_get_last_error());
}

WIN("KERNEL32.dll", BOOL, ReplaceFileW, LPCWSTR replaced, LPCWSTR replacement, LPCWSTR backup, DWORD flags,
    void *r1, void *r2) {
    (void)flags, (void)r1, (void)r2;
    char *a = ph_win_to_mac_path(replaced), *b = ph_win_to_mac_path(replacement);
    char *c = backup ? ph_win_to_mac_path(backup) : NULL;
    BOOL ok = TRUE;
    if (c && rename(a, c)) ok = fail_errno();
    if (ok && rename(b, a)) ok = fail_errno();
    free(a), free(b), free(c);
    return ok;
}

WIN("KERNEL32.dll", BOOL, DeleteVolumeMountPointW, LPCWSTR name) {
    (void)name;
    ph_set_last_error(ERROR_NOT_SUPPORTED);
    return FALSE;
}

WIN("KERNEL32.dll", DWORD, GetLogicalDrives, void) { return 1u << 25; }  // Z:

static WCHAR *win_cwd(void) {
    char cwd[PATH_MAX];
    if (!getcwd(cwd, sizeof cwd)) strcpy(cwd, "/");
    return ph_mac_to_win_path(cwd);
}

WIN("KERNEL32.dll", DWORD, GetCurrentDirectoryW, DWORD size, WCHAR *buf) {
    WCHAR *w = win_cwd();
    int r = ph_copy_wstr_out(w, buf, size);
    free(w);
    return (DWORD)r;
}

WIN("KERNEL32.dll", BOOL, SetCurrentDirectoryW, LPCWSTR name) { PATH_OP(chdir(path)) }

// Normalizes to "Z:\a\b": absolute (any drive, or rooted) or relative to the current directory; "." and ".." folded.
WIN("KERNEL32.dll", DWORD, GetFullPathNameW, LPCWSTR name, DWORD size, WCHAR *buf, WCHAR **filepart) {
    char *mac = ph_win_to_mac_path(name);
    char full[PATH_MAX * 2];
    bool rooted = name[0] == '\\' || name[0] == '/' || (name[0] && name[1] == ':');
    if (rooted) snprintf(full, sizeof full, "%s", mac);
    else {
        char cwd[PATH_MAX];
        if (!getcwd(cwd, sizeof cwd)) strcpy(cwd, "/");
        snprintf(full, sizeof full, "%s/%s", cwd, mac);
    }
    free(mac);
    // fold components
    char out[PATH_MAX * 2] = "";
    size_t len = 0;
    for (char *tok = strtok(full, "/"); tok; tok = strtok(NULL, "/")) {
        if (!strcmp(tok, ".")) continue;
        if (!strcmp(tok, "..")) {
            char *s = strrchr(out, '/');
            len = s ? (size_t)(s - out) : 0;
            out[len] = 0;
            continue;
        }
        len += snprintf(out + len, sizeof out - len, "/%s", tok);
    }
    size_t namelen = ph_wcslen(name);
    if (namelen && (name[namelen - 1] == '\\' || name[namelen - 1] == '/')) len += snprintf(out + len, sizeof out - len, "/");
    if (!out[0]) strcpy(out, "/");
    WCHAR *w = ph_mac_to_win_path(out);
    int r = ph_copy_wstr_out(w, buf, size);
    if (filepart && buf && (DWORD)r < size) {
        WCHAR *last = NULL;
        for (WCHAR *p = buf; *p; p++)
            if (*p == '\\') last = p;
        *filepart = (last && last[1]) ? last + 1 : NULL;
    }
    free(w);
    return (DWORD)r;
}

WIN("KERNEL32.dll", DWORD, GetLongPathNameW, LPCWSTR shortname, WCHAR *buf, DWORD size) {
    char *path = ph_win_to_mac_path(shortname);
    struct stat st;
    int missing = stat(path, &st);
    free(path);
    if (missing) { ph_set_last_error(ERROR_FILE_NOT_FOUND); return 0; }
    return (DWORD)ph_copy_wstr_out(shortname, buf, size);
}

WIN("KERNEL32.dll", DWORD, GetTempPathW, DWORD size, WCHAR *buf) {
    const char *t = getenv("TMPDIR");
    char tmp[PATH_MAX];
    snprintf(tmp, sizeof tmp, "%s", t && *t ? t : "/tmp/");
    if (tmp[strlen(tmp) - 1] != '/') strncat(tmp, "/", sizeof tmp - strlen(tmp) - 1);
    WCHAR *w = ph_mac_to_win_path(tmp);
    int r = ph_copy_wstr_out(w, buf, size);
    free(w);
    return (DWORD)r;
}

// ---- directory listing ---------------------------------------------------------------------------------------------
typedef struct {
    ph_handle h;
    DIR *dir;
    char *dirpath, *pattern;
} finder;

static void finder_close(ph_handle *h) {
    finder *f = (finder *)h;
    if (f->dir) closedir(f->dir);
    free(f->dirpath), free(f->pattern), free(f);
}

static bool win_match(const char *pattern, const char *name) {
    if (!strcmp(pattern, "*") || !strcmp(pattern, "*.*")) return true;
    return fnmatch(pattern, name, FNM_CASEFOLD) == 0;
}

// WIN32_FIND_DATAW: attrs 0, times 4/12/20, size hi 28 lo 32, reserved 36/40, name 44 (260 WCHAR), alt name 564.
static bool next_match(finder *f, uint8_t *data) {
    struct dirent *e;
    while ((e = readdir(f->dir))) {
        if (!win_match(f->pattern, e->d_name)) continue;
        char full[PATH_MAX * 2];
        snprintf(full, sizeof full, "%s/%s", f->dirpath, e->d_name);
        struct stat st;
        if (entry_stat(full, &st)) continue;
        memset(data, 0, 592);
        DWORD a = attributes_of(full, &st), hi = (DWORD)((uint64_t)st.st_size >> 32), lo = (DWORD)st.st_size;
        memcpy(data, &a, 4);
        put_ft(data + 4, st.st_birthtimespec);
        put_ft(data + 12, st.st_atimespec);
        put_ft(data + 20, st.st_mtimespec);
        memcpy(data + 28, &hi, 4);
        memcpy(data + 32, &lo, 4);
        WCHAR *w = ph_utf8_to_utf16(e->d_name);
        size_t n = ph_wcslen(w);
        if (n > 259) n = 259;
        memcpy(data + 44, w, n * 2);
        free(w);
        return true;
    }
    return false;
}

WIN("KERNEL32.dll", HANDLE, FindFirstFileExW, LPCWSTR name, int level, uint8_t *data, int op, void *filter,
    DWORD flags) {
    (void)level, (void)op, (void)filter, (void)flags;
    char *path = ph_win_to_mac_path(name);
    char *slash = strrchr(path, '/');
    finder *f = calloc(1, sizeof *f);
    f->h.kind = H_FIND;
    f->h.close = finder_close;
    if (slash) {
        *slash = 0;
        f->dirpath = strdup(slash == path ? "/" : path);
        f->pattern = strdup(slash + 1);
    } else {
        f->dirpath = strdup(".");
        f->pattern = strdup(path);
    }
    free(path);
    f->dir = opendir(f->dirpath);
    TRACE("FindFirstFileExW(%s / %s)", f->dirpath, f->pattern);
    if (!f->dir) {
        ph_set_last_error(errno == ENOENT ? ERROR_PATH_NOT_FOUND : ph_errno_to_win(errno));
        finder_close(&f->h);
        return INVALID_HANDLE_VALUE;
    }
    if (!next_match(f, data)) {
        finder_close(&f->h);
        ph_set_last_error(ERROR_FILE_NOT_FOUND);
        return INVALID_HANDLE_VALUE;
    }
    return ph_handle_new(&f->h);
}

WIN("KERNEL32.dll", BOOL, FindNextFileW, HANDLE h, uint8_t *data) {
    finder *f = (finder *)ph_handle_get(h, H_FIND);
    if (!f) return FALSE;
    if (next_match(f, data)) return TRUE;
    ph_set_last_error(ERROR_NO_MORE_FILES);
    return FALSE;
}

WIN("KERNEL32.dll", BOOL, FindClose, HANDLE h) { return ph_handle_close(h); }

// ntdll's NtQueryDirectoryFile: .NET's directory enumeration in Unity's Windows class libraries (Directory.GetFiles,
// EnumerateFiles, ...: FileSystemEnumerator.Windows) opens the folder with CreateFileW and reads its entries with it,
// as FILE_FULL_DIR_INFORMATION records. Synchronous: no event or APC is ever signalled.
#define STATUS_SUCCESS 0
#define STATUS_BUFFER_OVERFLOW 0x80000005u
#define STATUS_NO_MORE_FILES 0x80000006u
#define STATUS_INVALID_INFO_CLASS 0xC0000003u
#define STATUS_INFO_LENGTH_MISMATCH 0xC0000004u
#define STATUS_INVALID_HANDLE 0xC0000008u
#define STATUS_INVALID_PARAMETER 0xC000000Du
#define STATUS_NO_SUCH_FILE 0xC000000Fu
#define STATUS_ACCESS_DENIED 0xC0000022u

// The FILE_*_INFORMATION records: offsets of the name, of its length in bytes, of EaSize and FileId (0: none), and
// whether the times, sizes and attributes (8..59) are there. Each record starts 8-byte aligned.
static const struct { int cls, name, name_len, ea, id; bool full; } dir_classes[] = {
    {1, 64, 60, 0, 0, true},     // FileDirectoryInformation
    {2, 68, 60, 64, 0, true},    // FileFullDirectoryInformation
    {3, 94, 60, 64, 0, true},    // FileBothDirectoryInformation (no 8.3 short name)
    {12, 12, 8, 0, 0, false},    // FileNamesInformation
    {37, 104, 60, 64, 96, true}, // FileIdBothDirectoryInformation
    {38, 80, 60, 64, 72, true},  // FileIdFullDirectoryInformation
};

// Windows wildcards in a pattern: <, > and " are DOS_STAR, DOS_QM and DOS_DOT.
static char *dir_pattern(const uint8_t *name) {
    uint16_t bytes = 0;
    const WCHAR *w = NULL;
    if (name) memcpy(&bytes, name, 2), memcpy(&w, name + 8, 8);  // UNICODE_STRING: Length, MaximumLength, Buffer
    char *p = (w && bytes) ? ph_utf16_to_utf8(w, bytes / 2) : strdup("*");
    for (char *c = p; *c; c++) *c = *c == '<' ? '*' : *c == '>' ? '?' : *c == '"' ? '.' : *c;
    return p;
}

static LONG dir_status(uint8_t *iosb, uint32_t status, size_t written) {
    uint64_t s = status, n = written;
    if (iosb) memcpy(iosb, &s, 8), memcpy(iosb + 8, &n, 8);  // IO_STATUS_BLOCK: Status (pointer-sized), Information
    return (LONG)status;
}

WIN("KERNEL32.dll", LONG, NtQueryDirectoryFile, HANDLE h, HANDLE event, void *apc, void *apc_context, uint8_t *iosb,
    uint8_t *buf, ULONG len, int cls, uint8_t single, const uint8_t *name, uint8_t restart) {
    (void)event, (void)apc, (void)apc_context;
    file *f = (file *)ph_handle_get(h, H_FILE);
    if (!f || !f->path) return dir_status(iosb, STATUS_INVALID_HANDLE, 0);
    int k = 0, nclasses = sizeof dir_classes / sizeof dir_classes[0];
    while (k < nclasses && dir_classes[k].cls != cls) k++;
    if (k == nclasses) {
        ph_log("NtQueryDirectoryFile: information class %d not supported", cls);
        return dir_status(iosb, STATUS_INVALID_INFO_CLASS, 0);
    }
    if (!f->dir) {
        int fd = dup(f->fd);
        if (fd < 0 || !(f->dir = fdopendir(fd))) {
            if (fd >= 0) close(fd);
            return dir_status(iosb, STATUS_INVALID_PARAMETER, 0);  // not a directory
        }
        f->pattern = dir_pattern(name);
    } else if (restart) {
        rewinddir(f->dir);
        free(f->pending), f->pending = NULL;
        f->listed = false;
        if (name) free(f->pattern), f->pattern = dir_pattern(name);
    }
    TRACE("NtQueryDirectoryFile(%s, %s, class %d)", f->path, f->pattern, cls);
    size_t at = 0, last = 0;
    bool any = false;
    for (;;) {
        char *entry = f->pending;
        f->pending = NULL;
        if (!entry) {
            struct dirent *e = readdir(f->dir);
            if (!e) break;
            if (!win_match(f->pattern, e->d_name)) continue;
            entry = strdup(e->d_name);
        }
        char full[PATH_MAX * 2];
        snprintf(full, sizeof full, "%s/%s", f->path, entry);
        struct stat st;
        if (entry_stat(full, &st)) {
            free(entry);
            continue;
        }
        WCHAR *w = ph_utf8_to_utf16(entry);
        uint32_t name_bytes = (uint32_t)ph_wcslen(w) * 2;
        size_t start = (at + 7) & ~(size_t)7, size = dir_classes[k].name + name_bytes;
        if (start + size > len) {  // keep it for the next call
            free(w);
            f->pending = entry;
            if (!any) return dir_status(iosb, len < (ULONG)dir_classes[k].name ? STATUS_INFO_LENGTH_MISMATCH
                                                                                : STATUS_BUFFER_OVERFLOW, 0);
            break;
        }
        uint8_t *r = buf + start;
        memset(r, 0, dir_classes[k].name);
        if (any) {
            uint32_t next = (uint32_t)(start - last);
            memcpy(buf + last, &next, 4);
        }
        if (dir_classes[k].full) {
            put_ft(r + 8, st.st_birthtimespec);
            put_ft(r + 16, st.st_atimespec);
            put_ft(r + 24, st.st_mtimespec);
            put_ft(r + 32, st.st_ctimespec);
            int64_t eof = S_ISDIR(st.st_mode) ? 0 : st.st_size, alloc = (int64_t)st.st_blocks * 512;
            DWORD a = attributes_of(full, &st);
            memcpy(r + 40, &eof, 8), memcpy(r + 48, &alloc, 8), memcpy(r + 56, &a, 4);
        }
        if (dir_classes[k].id) {
            uint64_t id = st.st_ino;
            memcpy(r + dir_classes[k].id, &id, 8);
        }
        memcpy(r + dir_classes[k].name_len, &name_bytes, 4);
        memcpy(r + dir_classes[k].name, w, name_bytes);
        free(w), free(entry);
        last = start, at = start + size, any = true;
        if (single) break;
    }
    if (!any) return dir_status(iosb, f->listed ? STATUS_NO_MORE_FILES : STATUS_NO_SUCH_FILE, 0);
    f->listed = true;
    return dir_status(iosb, STATUS_SUCCESS, at);
}

// ntdll's NtCreateFile: .NET's recursive directory enumeration opens each subfolder by its name relative to the
// parent folder's handle (OBJECT_ATTRIBUTES.RootDirectory). Opens and creates files and folders as CreateFileW does.
#define STATUS_OBJECT_NAME_NOT_FOUND 0xC0000034u
#define STATUS_OBJECT_NAME_COLLISION 0xC0000035u
#define STATUS_OBJECT_PATH_NOT_FOUND 0xC000003Au
#define STATUS_FILE_IS_A_DIRECTORY 0xC00000BAu
#define STATUS_NOT_A_DIRECTORY 0xC0000103u
#define FILE_DIRECTORY_FILE 0x1
#define FILE_NON_DIRECTORY_FILE 0x40
#define FILE_DELETE_ON_CLOSE 0x1000

WIN("KERNEL32.dll", LONG, NtCreateFile, HANDLE *out, DWORD access, const uint8_t *attrs, uint8_t *iosb,
    int64_t *alloc_size, ULONG file_attrs, ULONG share, ULONG disposition, ULONG options, void *ea, ULONG ea_len) {
    (void)alloc_size, (void)file_attrs, (void)share, (void)ea, (void)ea_len;
    HANDLE root = NULL;
    const uint8_t *us = NULL;
    const WCHAR *w = NULL;
    uint16_t bytes = 0;
    if (!out || !attrs) return dir_status(iosb, STATUS_INVALID_PARAMETER, 0);
    memcpy(&root, attrs + 8, 8), memcpy(&us, attrs + 16, 8);  // OBJECT_ATTRIBUTES: RootDirectory, ObjectName
    if (us) memcpy(&bytes, us, 2), memcpy(&w, us + 8, 8);
    WCHAR *name = calloc(bytes / 2 + 1, sizeof(WCHAR));
    if (w) memcpy(name, w, bytes);
    char *path;
    if (root) {
        file *dir = (file *)ph_handle_get(root, H_FILE);
        if (!dir || !dir->path) {
            free(name);
            return dir_status(iosb, STATUS_INVALID_HANDLE, 0);
        }
        char *rel = ph_utf16_to_utf8(name, -1);
        for (char *c = rel; *c; c++) *c = *c == '\\' ? '/' : *c;
        path = malloc(strlen(dir->path) + strlen(rel) + 2);
        sprintf(path, *rel ? "%s/%s" : "%s", dir->path, rel);
        free(rel);
    } else {
        path = ph_win_to_mac_path(name);  // "\??\Z:\a\b"
    }
    free(name);
    bool rd = access & (GENERIC_READ | GENERIC_ALL | FILE_READ_DATA);
    bool wr = access & (GENERIC_WRITE | GENERIC_ALL | FILE_WRITE_DATA | FILE_APPEND_DATA);
    int oflags = (options & FILE_DIRECTORY_FILE) ? O_RDONLY : (rd && wr) ? O_RDWR : wr ? O_WRONLY : O_RDONLY;
    // FILE_SUPERSEDE, FILE_OPEN, FILE_CREATE, FILE_OPEN_IF, FILE_OVERWRITE, FILE_OVERWRITE_IF
    static const int dispositions[] = {O_CREAT | O_TRUNC, 0, O_CREAT | O_EXCL, O_CREAT, O_TRUNC, O_CREAT | O_TRUNC};
    if (disposition > 5) {
        free(path);
        return dir_status(iosb, STATUS_INVALID_PARAMETER, 0);
    }
    struct stat st;
    bool existed = stat(path, &st) == 0;
    int fd = -1;
    if ((options & FILE_DIRECTORY_FILE) && (dispositions[disposition] & O_CREAT) &&
        mkdir(path, 0777) && !(errno == EEXIST && !(dispositions[disposition] & O_EXCL)))
        fd = -2;  // errno says why
    else if (options & FILE_DIRECTORY_FILE)
        fd = open(path, O_RDONLY | O_CLOEXEC);
    else
        fd = open(path, oflags | dispositions[disposition] | O_CLOEXEC, 0666);
    if (fd == -1 && errno == EISDIR) fd = open(path, O_RDONLY | O_CLOEXEC);
    TRACE("NtCreateFile(%s, 0x%x, disp %u, options 0x%x) -> fd %d", path, access, disposition, options, fd);
    if (fd < 0) {
        uint32_t status = errno == EEXIST                     ? STATUS_OBJECT_NAME_COLLISION
                          : errno == EACCES || errno == EPERM ? STATUS_ACCESS_DENIED
                          : errno == ENOTDIR                  ? STATUS_OBJECT_PATH_NOT_FOUND
                                                              : STATUS_OBJECT_NAME_NOT_FOUND;
        if (errno == ENOENT) {
            char *slash = strrchr(path, '/');
            if (slash && slash != path) {
                *slash = 0;
                if (stat(path, &st)) status = STATUS_OBJECT_PATH_NOT_FOUND;
            }
        }
        free(path);
        return dir_status(iosb, status, 0);
    }
    fstat(fd, &st);
    uint32_t wrong = ((options & FILE_DIRECTORY_FILE) && !S_ISDIR(st.st_mode))      ? STATUS_NOT_A_DIRECTORY
                     : ((options & FILE_NON_DIRECTORY_FILE) && S_ISDIR(st.st_mode)) ? STATUS_FILE_IS_A_DIRECTORY
                                                                                    : 0;
    if (wrong) {
        close(fd);
        free(path);
        return dir_status(iosb, wrong, 0);
    }
    *out = file_handle(fd, path, false);
    ((file *)ph_handle_get(*out, H_FILE))->delete_on_close = options & FILE_DELETE_ON_CLOSE;
    free(path);
    // FILE_SUPERSEDED 0, FILE_OPENED 1, FILE_CREATED 2, FILE_OVERWRITTEN 3
    int how = !existed ? 2 : disposition == 0 ? 0 : (dispositions[disposition] & O_TRUNC) ? 3 : 1;
    return dir_status(iosb, STATUS_SUCCESS, (size_t)how);
}

WIN("KERNEL32.dll", ULONG, RtlNtStatusToDosError, LONG status) {
    switch ((uint32_t)status) {
    case STATUS_SUCCESS: return ERROR_SUCCESS;
    case STATUS_NO_MORE_FILES: return ERROR_NO_MORE_FILES;
    case STATUS_NO_SUCH_FILE:
    case STATUS_OBJECT_NAME_NOT_FOUND: return ERROR_FILE_NOT_FOUND;
    case STATUS_OBJECT_PATH_NOT_FOUND: return ERROR_PATH_NOT_FOUND;
    case STATUS_OBJECT_NAME_COLLISION: return ERROR_ALREADY_EXISTS;
    case STATUS_NOT_A_DIRECTORY: return 267;  // ERROR_DIRECTORY
    case STATUS_INVALID_HANDLE: return ERROR_INVALID_HANDLE;
    case STATUS_FILE_IS_A_DIRECTORY:
    case STATUS_ACCESS_DENIED: return ERROR_ACCESS_DENIED;
    case STATUS_INVALID_PARAMETER:
    case STATUS_INVALID_INFO_CLASS: return ERROR_INVALID_PARAMETER;
    case STATUS_INFO_LENGTH_MISMATCH: return 24;  // ERROR_BAD_LENGTH
    case STATUS_BUFFER_OVERFLOW: return 234;      // ERROR_MORE_DATA
    default: return 317;                          // ERROR_MR_MID_NOT_FOUND, as Windows answers an unknown status
    }
}

// ---- standard handles and the console ------------------------------------------------------------------------------
WIN("KERNEL32.dll", HANDLE, GetStdHandle, DWORD which) {
    int i = (int)(-10 - (int32_t)which);  // -10 in, -11 out, -12 err
    if (i < 0 || i > 2) { ph_set_last_error(ERROR_INVALID_PARAMETER); return INVALID_HANDLE_VALUE; }
    return std_handles[i];
}

WIN("KERNEL32.dll", BOOL, SetStdHandle, DWORD which, HANDLE h) {
    int i = (int)(-10 - (int32_t)which);
    if (i < 0 || i > 2) { ph_set_last_error(ERROR_INVALID_PARAMETER); return FALSE; }
    std_handles[i] = h;
    return TRUE;
}

WIN("KERNEL32.dll", BOOL, GetConsoleMode, HANDLE h, DWORD *mode) {
    int fd = ph_file_fd(h);
    if (fd < 0 || !isatty(fd)) { ph_set_last_error(ERROR_INVALID_HANDLE); return FALSE; }
    *mode = 3;
    return TRUE;
}

WIN("KERNEL32.dll", BOOL, WriteConsoleW, HANDLE h, const WCHAR *s, DWORD n, DWORD *written, void *reserved) {
    (void)reserved;
    int fd = ph_file_fd(h);
    if (fd < 0) return FALSE;
    char *u = ph_utf16_to_utf8(s, (int)n);
    ssize_t r = write(fd, u, strlen(u));
    free(u);
    if (r < 0) return fail_errno();
    if (written) *written = n;
    return TRUE;
}

WIN("KERNEL32.dll", BOOL, ReadConsoleW, HANDLE h, WCHAR *buf, DWORD n, DWORD *got, void *control) {
    (void)control;
    int fd = ph_file_fd(h);
    if (fd < 0) return FALSE;
    char tmp[4096];
    ssize_t r = read(fd, tmp, n < sizeof tmp ? n : sizeof tmp);
    if (r < 0) return fail_errno();
    *got = (DWORD)ph_utf8_to_utf16_buf(tmp, (int)r, buf, (int)n);
    return TRUE;
}

WIN("KERNEL32.dll", UINT, GetConsoleOutputCP, void) { return 65001; }
WIN("KERNEL32.dll", UINT, GetConsoleCP, void) { return 65001; }

#if PH_NATIVE
#include "bridges/k32_file.inc"  // generated by tools/gen_bridges.py
#endif
