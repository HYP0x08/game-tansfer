// pehost's directory listing stand-ins called as the game's Windows code calls them (test_il2cpp.PehostRuntimeTests):
// ntdll's NtQueryDirectoryFile on a folder opened with CreateFileW, as .NET's FileSystemEnumerator.Windows does.
// Built with pehost's runtime sources; usage: pehost_files_test <empty folder>. Prints "N checks, F failed".
#include "pehost.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define FILE_LIST_DIRECTORY 0x1
#define OPEN_EXISTING 3
#define FILE_FLAG_BACKUP_SEMANTICS 0x02000000u
#define FILE_ATTRIBUTE_DIRECTORY 0x10
#define FILE_ATTRIBUTE_REPARSE_POINT 0x400
#define FileFullDirectoryInformation 2
#define FileNamesInformation 12
#define FileIdFullDirectoryInformation 38

extern void ph_files_init(void);
void ph_dll_notify(DWORD reason) { (void)reason; }  // lib.c's: no DLL is loaded here

typedef HANDLE (*create_file_fn)(LPCWSTR, DWORD, DWORD, void *, DWORD, DWORD, HANDLE);
typedef LONG (*query_fn)(HANDLE, HANDLE, void *, void *, uint8_t *, uint8_t *, ULONG, int, uint8_t, const uint8_t *,
                         uint8_t);
typedef BOOL (*close_fn)(HANDLE);
typedef ULONG (*to_dos_fn)(LONG);

static int checks, failed;
#define CHECK(cond, ...)                                   \
    do {                                                   \
        checks++;                                          \
        if (!(cond)) {                                     \
            failed++;                                      \
            printf("FAIL line %d: ", __LINE__);            \
            printf(__VA_ARGS__);                           \
            printf("\n");                                  \
        }                                                  \
    } while (0)

static void *stand_in(const char *dll, const char *name) {
    const ph_export *e = ph_find_export(dll, name, 0);
    if (!e) printf("FAIL: %s!%s is not exported\n", dll, name), exit(1);
    return e->host;
}

static create_file_fn create_file;
static query_fn query;
static close_fn close_handle;

static HANDLE open_dir(const char *path) {
    WCHAR *w = ph_mac_to_win_path(path);
    HANDLE h = create_file(w, FILE_LIST_DIRECTORY, 7, NULL, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, NULL);
    free(w);
    return h;
}

typedef struct {
    char name[256];
    DWORD attrs;
    int64_t size;
} entry;

// Reads FILE_FULL_DIR_INFORMATION records (offsets: next 0, size 40, attributes 56, name length 60, name 68).
static int parse_full(const uint8_t *buf, size_t got, entry *out, int max) {
    int n = 0;
    size_t at = 0;
    for (;;) {
        uint32_t next, name_len;
        memcpy(&next, buf + at, 4);
        memcpy(&name_len, buf + at + 60, 4);
        CHECK(at % 8 == 0, "record at %zu is not 8-byte aligned", at);
        CHECK(at + 68 + name_len <= got, "record at %zu passes the %zu bytes written", at, got);
        if (n < max) {
            char *u = ph_utf16_to_utf8((const WCHAR *)(buf + at + 68), (int)name_len / 2);
            snprintf(out[n].name, sizeof out[n].name, "%s", u);
            free(u);
            memcpy(&out[n].attrs, buf + at + 56, 4);
            memcpy(&out[n].size, buf + at + 40, 8);
        }
        n++;
        if (!next) break;
        at += next;
    }
    return n;
}

static const entry *find(const entry *e, int n, const char *name) {
    for (int i = 0; i < n; i++)
        if (!strcmp(e[i].name, name)) return &e[i];
    return NULL;
}

static uint8_t *pattern(const char *p, WCHAR **keep) {
    static uint8_t us[16];
    *keep = ph_utf8_to_utf16(p);
    uint16_t len = (uint16_t)(ph_wcslen(*keep) * 2);
    memset(us, 0, sizeof us);
    memcpy(us, &len, 2), memcpy(us + 2, &len, 2), memcpy(us + 8, keep, 8);
    return us;
}

typedef LONG (*create_fn)(HANDLE *, DWORD, const uint8_t *, uint8_t *, int64_t *, ULONG, ULONG, ULONG, ULONG, void *,
                          ULONG);

// OBJECT_ATTRIBUTES (Length 0, RootDirectory 8, ObjectName 16, ...) naming `name`, relative to `root` if given.
static const uint8_t *object(uint8_t *oa, HANDLE root, const char *name, WCHAR **keep) {
    uint8_t *us = pattern(name, keep);
    uint32_t len = 48;
    memset(oa, 0, 48);
    memcpy(oa, &len, 4), memcpy(oa + 8, &root, 8), memcpy(oa + 16, &us, 8);
    return oa;
}

static void write_file(const char *dir, const char *name, const char *text) {
    char p[1024];
    snprintf(p, sizeof p, "%s/%s", dir, name);
    FILE *f = fopen(p, "w");
    fputs(text, f);
    fclose(f);
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    const char *dir = argv[1];
    char p[1024], q[1024];
    ph_files_init();
    create_file = stand_in("KERNEL32.dll", "CreateFileW");
    close_handle = stand_in("KERNEL32.dll", "CloseHandle");
    query = stand_in("ntdll.dll", "NtQueryDirectoryFile");  // ntdll resolves to the KERNEL32 stand-ins
    to_dos_fn to_dos = stand_in("ntdll.dll", "RtlNtStatusToDosError");

    write_file(dir, "a.txt", "hello");
    write_file(dir, "\xe6\x97\xa5\xe6\x9c\xac.txt", "x");  // 日本.txt
    write_file(dir, ".hidden", "");
    snprintf(p, sizeof p, "%s/sub", dir);
    mkdir(p, 0755);
    write_file(p, "inner.txt", "abc");
    snprintf(q, sizeof q, "%s/link_dir", dir);
    symlink("sub", q);
    snprintf(q, sizeof q, "%s/link_file", dir);
    symlink("a.txt", q);
    snprintf(q, sizeof q, "%s/dangling", dir);
    symlink("nowhere", q);

    uint8_t buf[4096], iosb[16];
    entry e[32];
    uint64_t info;

    // the whole folder in one call, then the end
    HANDLE h = open_dir(dir);
    CHECK(h != INVALID_HANDLE_VALUE, "CreateFileW on the folder failed");
    LONG st = query(h, NULL, NULL, NULL, iosb, buf, sizeof buf, FileFullDirectoryInformation, 0, NULL, 0);
    memcpy(&info, iosb + 8, 8);
    CHECK(st == 0, "first call: status 0x%x", (uint32_t)st);
    int n = parse_full(buf, info, e, 32);
    CHECK(n == 9, "%d entries, not 9 (., .., 7 names)", n);
    const entry *x = find(e, n, "a.txt");
    CHECK(x && x->size == 5 && !(x->attrs & FILE_ATTRIBUTE_DIRECTORY), "a.txt: size 5, a file");
    CHECK(find(e, n, ".") && find(e, n, ".."), ". and .. are listed, as on Windows");
    CHECK(find(e, n, "\xe6\x97\xa5\xe6\x9c\xac.txt"), "the UTF-8 name comes back");
    x = find(e, n, "sub");
    CHECK(x && (x->attrs & FILE_ATTRIBUTE_DIRECTORY) && x->size == 0, "sub: a folder of size 0");
    x = find(e, n, "link_dir");
    CHECK(x && (x->attrs & FILE_ATTRIBUTE_DIRECTORY) && !(x->attrs & FILE_ATTRIBUTE_REPARSE_POINT),
          "a link to a folder is that folder");
    x = find(e, n, "link_file");
    CHECK(x && x->size == 5 && !(x->attrs & FILE_ATTRIBUTE_DIRECTORY), "a link to a file is that file");
    x = find(e, n, "dangling");
    CHECK(x && (x->attrs & FILE_ATTRIBUTE_REPARSE_POINT), "a link to nothing is a reparse point");
    st = query(h, NULL, NULL, NULL, iosb, buf, sizeof buf, FileFullDirectoryInformation, 0, NULL, 0);
    CHECK((uint32_t)st == 0x80000006u, "after the last entry: STATUS_NO_MORE_FILES, not 0x%x", (uint32_t)st);

    // RestartScan lists it again; one entry per call with ReturnSingleEntry
    int singles = 0;
    for (uint8_t restart = 1;; restart = 0) {
        st = query(h, NULL, NULL, NULL, iosb, buf, sizeof buf, FileFullDirectoryInformation, 1, NULL, restart);
        if (st) break;
        memcpy(&info, iosb + 8, 8);
        singles += parse_full(buf, info, e, 32);
    }
    CHECK(singles == 9 && (uint32_t)st == 0x80000006u, "one at a time: %d entries, then 0x%x", singles, (uint32_t)st);

    // a buffer for about one record at a time: nothing is lost between calls
    int small = 0;
    for (uint8_t restart = 1;; restart = 0) {
        st = query(h, NULL, NULL, NULL, iosb, buf, 96, FileFullDirectoryInformation, 0, NULL, restart);
        if (st) break;
        memcpy(&info, iosb + 8, 8);
        small += parse_full(buf, info, e, 32);
    }
    CHECK(small == 9, "96-byte buffer: %d entries", small);
    st = query(h, NULL, NULL, NULL, iosb, buf, 60, FileFullDirectoryInformation, 0, NULL, 1);
    CHECK((uint32_t)st == 0xC0000004u, "a buffer smaller than a record: STATUS_INFO_LENGTH_MISMATCH, not 0x%x",
          (uint32_t)st);
    close_handle(h);

    // a pattern on the first call; none matching is STATUS_NO_SUCH_FILE (.NET's STATUS_FILE_NOT_FOUND)
    WCHAR *keep;
    h = open_dir(dir);
    st = query(h, NULL, NULL, NULL, iosb, buf, sizeof buf, FileFullDirectoryInformation, 0, pattern("*.TXT", &keep), 0);
    memcpy(&info, iosb + 8, 8);
    n = st ? 0 : parse_full(buf, info, e, 32);
    CHECK(n == 2 && find(e, n, "a.txt"), "*.TXT: %d entries (a.txt and the Japanese name)", n);
    free(keep);
    close_handle(h);
    h = open_dir(dir);
    st = query(h, NULL, NULL, NULL, iosb, buf, sizeof buf, FileFullDirectoryInformation, 0, pattern("*.zzz", &keep), 0);
    CHECK((uint32_t)st == 0xC000000Fu, "nothing matches: 0x%x", (uint32_t)st);
    CHECK(to_dos(st) == ERROR_FILE_NOT_FOUND, "RtlNtStatusToDosError: ERROR_FILE_NOT_FOUND");
    free(keep);
    close_handle(h);

    // other record layouts
    h = open_dir(dir);
    st = query(h, NULL, NULL, NULL, iosb, buf, sizeof buf, FileNamesInformation, 1, NULL, 0);
    uint32_t len;
    memcpy(&len, buf + 8, 4);
    CHECK(st == 0 && len == 2 && buf[12] == '.', "FileNamesInformation: name length at 8, name at 12");
    st = query(h, NULL, NULL, NULL, iosb, buf, sizeof buf, FileIdFullDirectoryInformation, 0, NULL, 1);
    uint64_t id;
    memcpy(&id, buf + 72, 8);
    CHECK(st == 0 && id != 0, "FileIdFullDirectoryInformation: the file id at 72");
    st = query(h, NULL, NULL, NULL, iosb, buf, sizeof buf, 99, 0, NULL, 1);
    CHECK((uint32_t)st == 0xC0000003u, "an unknown class: STATUS_INVALID_INFO_CLASS");
    close_handle(h);

    // NtCreateFile: a subfolder by its name relative to the parent's handle, as .NET's recursive enumeration opens it
    // (FILE_LIST_DIRECTORY | SYNCHRONIZE, FILE_OPEN, FILE_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT | ...)
    create_fn nt_create = stand_in("ntdll.dll", "NtCreateFile");
    HANDLE parent = open_dir(dir), sub = NULL;
    uint8_t oa[48];
    st = nt_create(&sub, 0x100001, object(oa, parent, "sub", &keep), iosb, NULL, 0, 7, 1, 0x4021, NULL, 0);
    free(keep);
    CHECK(st == 0 && sub, "NtCreateFile(sub relative to its parent): 0x%x", (uint32_t)st);
    memcpy(&info, iosb + 8, 8);
    CHECK(info == 1, "FILE_OPENED, not %llu", (unsigned long long)info);
    st = query(sub, NULL, NULL, NULL, iosb, buf, sizeof buf, FileFullDirectoryInformation, 0, NULL, 0);
    memcpy(&info, iosb + 8, 8);
    n = st ? 0 : parse_full(buf, info, e, 32);
    CHECK(n == 3 && find(e, n, "inner.txt") && find(e, n, "inner.txt")->size == 3, "sub lists ., .. and inner.txt");
    close_handle(sub);
    st = nt_create(&sub, 0x100001, object(oa, parent, "link_dir", &keep), iosb, NULL, 0, 7, 1, 0x4021, NULL, 0);
    free(keep);
    CHECK(st == 0, "a link to a folder opens as that folder: 0x%x", (uint32_t)st);
    if (!st) close_handle(sub);
    st = nt_create(&sub, 0x100001, object(oa, parent, "nope", &keep), iosb, NULL, 0, 7, 1, 0x4021, NULL, 0);
    free(keep);
    CHECK((uint32_t)st == 0xC0000034u && to_dos(st) == ERROR_FILE_NOT_FOUND, "a missing name: 0x%x", (uint32_t)st);
    st = nt_create(&sub, 0x100001, object(oa, parent, "a.txt", &keep), iosb, NULL, 0, 7, 1, 0x4021, NULL, 0);
    free(keep);
    CHECK((uint32_t)st == 0xC0000103u, "a file opened as a folder: STATUS_NOT_A_DIRECTORY, not 0x%x", (uint32_t)st);
    st = nt_create(&sub, 0x100001, object(oa, parent, "made", &keep), iosb, NULL, 0, 7, 2, 0x1, NULL, 0);
    free(keep);
    memcpy(&info, iosb + 8, 8);
    snprintf(q, sizeof q, "%s/made", dir);
    struct stat made;
    CHECK(st == 0 && info == 2 && !stat(q, &made) && S_ISDIR(made.st_mode), "FILE_CREATE of a folder makes it");
    if (!st) close_handle(sub);
    close_handle(parent);
    snprintf(p, sizeof p, "%s/sub", dir);
    WCHAR *win = ph_mac_to_win_path(p);  // "\??\Z:\...\sub", no RootDirectory
    char *nt = ph_utf16_to_utf8(win, -1);
    snprintf(q, sizeof q, "\\??\\%s", nt);
    free(win), free(nt);
    st = nt_create(&sub, 0x100001, object(oa, NULL, q, &keep), iosb, NULL, 0, 7, 1, 0x4021, NULL, 0);
    free(keep);
    CHECK(st == 0, "an absolute NT path: 0x%x", (uint32_t)st);
    if (!st) close_handle(sub);

    // a file is not a folder
    snprintf(p, sizeof p, "%s/a.txt", dir);
    h = open_dir(p);
    st = query(h, NULL, NULL, NULL, iosb, buf, sizeof buf, FileFullDirectoryInformation, 0, NULL, 0);
    CHECK((uint32_t)st == 0xC000000Du, "a file handle: STATUS_INVALID_PARAMETER, not 0x%x", (uint32_t)st);
    close_handle(h);

    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
