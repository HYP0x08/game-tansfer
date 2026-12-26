// pehost's stand-ins for the rest of what a Unity 2022.3 game's runtime imports, called as the game's code calls them
// (test_il2cpp.PehostRuntimeTests): the user, computer and module names, the Windows version, CryptoAPI random numbers,
// anonymous pipes, COM's context token, BSTRs and SAFEARRAYs, and Winsock (no sockets: the network is down). Buffer
// sizes are those the game's own calls pass. Built with pehost's runtime sources. Prints "N checks, F failed".
#include "pehost.h"

#include <netdb.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

void ph_dll_notify(DWORD reason) { (void)reason; }  // lib.c's: no DLL is loaded here
extern void ph_files_init(void);
extern ph_thread *ph_adopt_thread(void);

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

static void *stand_in(const char *dll, const char *name, int ordinal) {
    const ph_export *e = ph_find_export(dll, name, ordinal);
    if (!e) printf("FAIL: %s!%s#%d is not exported\n", dll, name ? name : "", ordinal), exit(1);
    return e->host;
}
#define K32(name) stand_in("KERNEL32.dll", #name, 0)
#define WS(ord) stand_in("WS2_32.dll", NULL, ord)
#define OLE(ord) stand_in("OLEAUT32.dll", NULL, ord)

static DWORD (*last_error)(void);
static void (*set_last_error)(DWORD);

static char *narrow(const WCHAR *w) { return ph_utf16_to_utf8(w, -1); }

static void names_and_version(void) {
    BOOL (*user)(WCHAR *, DWORD *) = stand_in("ADVAPI32.dll", "GetUserNameW", 0);
    BOOL (*computer)(WCHAR *, DWORD *) = K32(GetComputerNameW);
    DWORD (*base_name)(HANDLE, HMODULE, WCHAR *, DWORD) = K32(K32GetModuleBaseNameW);
    BOOL (*version)(uint8_t *) = K32(GetVersionExW);
    BOOL (*exit_code)(HANDLE, DWORD *) = K32(GetExitCodeProcess);
    WCHAR buf[300];
    DWORD n;

    struct passwd *pw = getpwuid(getuid());
    n = 257;
    CHECK(user(buf, &n), "GetUserNameW failed: %u", last_error());
    char *u = narrow(buf);
    CHECK(pw && !strcmp(u, pw->pw_name), "user '%s', not the login name", u);
    CHECK(n == strlen(u) + 1, "GetUserNameW size %u: counts the NUL", n);
    DWORD small = 1;
    CHECK(!user(buf, &small) && last_error() == ERROR_INSUFFICIENT_BUFFER && small == n,
          "small buffer: error %u, size %u", last_error(), small);
    free(u);

    char host[256];
    gethostname(host, sizeof host);
    host[strcspn(host, ".")] = 0;
    host[15] = 0;
    n = 16;  // MAX_COMPUTERNAME_LENGTH + 1, as the game passes
    CHECK(computer(buf, &n), "GetComputerNameW failed: %u", last_error());
    char *c = narrow(buf);
    CHECK(!strcmp(c, host), "computer '%s', not '%s'", c, host);
    CHECK(n == strlen(c) && n <= 15, "GetComputerNameW size %u: no NUL, at most 15", n);
    small = 1;
    CHECK(!computer(buf, &small) && last_error() == ERROR_BUFFER_OVERFLOW && small == n + 1,
          "small buffer: error %u, size %u", last_error(), small);
    free(c);

    n = base_name(PSEUDO_PROCESS, NULL, buf, 256);  // as the game asks: the executable
    char *b = narrow(buf);
    CHECK(n == 14 && !strcmp(b, "LanternRun.exe"), "base name '%s' (%u)", b, n);
    free(b);
    n = base_name(PSEUDO_PROCESS, ph_game.base, buf, 256);
    b = narrow(buf);
    CHECK(n == 16 && !strcmp(b, "GameAssembly.dll"), "the DLL's base name '%s' (%u)", b, n);
    free(b);
    CHECK(base_name(PSEUDO_PROCESS, NULL, buf, 5) == 4 && buf[4] == 0, "truncated: %zu", ph_wcslen(buf));
    CHECK(base_name((HANDLE)0x1234, NULL, buf, 256) == 0 && last_error() == ERROR_INVALID_HANDLE, "other process");

    uint8_t v[300];
    memset(v, 0xee, sizeof v);
    DWORD size = 276;  // OSVERSIONINFOW, as the game passes
    memcpy(v, &size, 4);
    CHECK(version(v), "GetVersionExW(276) failed");
    DWORD f[4];
    memcpy(f, v + 4, sizeof f);
    CHECK(f[0] == 10 && f[1] == 0 && f[2] == 19045 && f[3] == 2, "version %u.%u.%u platform %u", f[0], f[1], f[2], f[3]);
    CHECK(v[20] == 0 && v[21] == 0, "szCSDVersion not empty");
    CHECK(v[276] == 0xee && v[283] == 0xee, "wrote past the 276 bytes");
    size = 284;
    memcpy(v, &size, 4);
    CHECK(version(v) && v[282] == 1 && v[284] == 0xee, "GetVersionExW(284): product type %u", v[282]);
    size = 100;
    memcpy(v, &size, 4);
    v[4] = 0xab;
    CHECK(!version(v) && last_error() == ERROR_INSUFFICIENT_BUFFER && v[4] == 0xab, "size 100 accepted");

    DWORD code = 0;
    CHECK(exit_code(PSEUDO_PROCESS, &code) && code == STILL_ACTIVE, "exit code %u", code);
    CHECK(!exit_code((HANDLE)0x1234, &code) && last_error() == ERROR_INVALID_HANDLE, "other process's exit code");
}

static void crypto(void) {
    BOOL (*acquire)(uintptr_t *, LPCWSTR, LPCWSTR, DWORD, DWORD) = stand_in("ADVAPI32.dll", "CryptAcquireContextW", 0);
    BOOL (*gen)(uintptr_t, DWORD, uint8_t *) = stand_in("ADVAPI32.dll", "CryptGenRandom", 0);
    BOOL (*release)(uintptr_t, DWORD) = stand_in("ADVAPI32.dll", "CryptReleaseContext", 0);
    uintptr_t prov = 0;
    CHECK(acquire(&prov, NULL, NULL, 24, 0xF0000000u) && prov, "CryptAcquireContextW: %#lx", (unsigned long)prov);
    uint8_t a[64] = {0}, b[64] = {0}, zero[64] = {0};
    CHECK(gen(prov, sizeof a, a) && gen(prov, sizeof b, b), "CryptGenRandom failed");
    CHECK(memcmp(a, zero, 64) && memcmp(a, b, 64), "CryptGenRandom gave zeros or the same bytes twice");
    CHECK(!gen(prov + 1, 4, a) && last_error() == 0x80090001u, "a provider not acquired: %#x", last_error());
    CHECK(release(prov, 0), "CryptReleaseContext failed");
}

static void pipes(void) {
    BOOL (*create)(HANDLE *, HANDLE *, void *, DWORD) = K32(CreatePipe);
    BOOL (*rd)(HANDLE, void *, DWORD, DWORD *, void *) = K32(ReadFile);
    BOOL (*wr)(HANDLE, const void *, DWORD, DWORD *, void *) = K32(WriteFile);
    DWORD (*type)(HANDLE) = K32(GetFileType);
    BOOL (*cancel)(HANDLE, void *) = K32(CancelIoEx);
    BOOL (*close_handle)(HANDLE) = K32(CloseHandle);
    struct { DWORD length; void *descriptor; BOOL inherit; } sa = {24, NULL, TRUE};  // as the game's runtime passes
    HANDLE r = NULL, w = NULL;
    CHECK(create(&r, &w, &sa, 0) && r && w && r != w, "CreatePipe failed: %u", last_error());
    CHECK(type(r) == 3 && type(w) == 3, "GetFileType: %u %u, not FILE_TYPE_PIPE", type(r), type(w));
    DWORD n = 0;
    char got[16] = {0};
    CHECK(wr(w, "hello", 5, &n, NULL) && n == 5, "WriteFile: %u", n);
    CHECK(rd(r, got, sizeof got, &n, NULL) && n == 5 && !memcmp(got, "hello", 5), "ReadFile: %u '%s'", n, got);
    CHECK(!cancel(r, NULL) && last_error() == ERROR_NOT_FOUND, "CancelIoEx: nothing pending, error %u", last_error());
    CHECK(!cancel((HANDLE)0x7777, NULL) && last_error() == ERROR_INVALID_HANDLE, "CancelIoEx on no handle");
    close_handle(r);
    CHECK(!wr(w, "x", 1, &n, NULL) && last_error() == ERROR_BROKEN_PIPE, "write with no reader: error %u (alive)",
          last_error());
    close_handle(w);
}

static const uint8_t IID_IComThreadingInfo[16] = {0xce, 1, 0, 0, 0, 0, 0, 0, 0xc0, 0, 0, 0, 0, 0, 0, 0x46};
static void com_context(void) {
    HRESULT (*token_of)(uintptr_t *) = stand_in("ole32.dll", "CoGetContextToken", 0);
    HRESULT (*apartment)(int *, int *) = stand_in("ole32.dll", "CoGetApartmentType", 0);
    static const char *const methods[] = {"QueryInterface", "AddRef", "Release", "GetCurrentApartmentType",
                                          "GetCurrentThreadType"};
    uintptr_t token = 0;
    CHECK(token_of(&token) == 0 && token, "CoGetContextToken: %#lx", (unsigned long)token);
    if (!token) return;
    void *const *vtbl = *(void *const *const *)token;
    for (int i = 0; i < 5; i++) {
        const ph_export *e = ph_find_export("pehost-com-context", methods[i], 0);
        CHECK(e && vtbl[i] == e->addr, "vtable slot %d is not the %s stand-in", i, methods[i]);
    }
    HRESULT (*qi)(uintptr_t, const uint8_t *, void **) = stand_in("pehost-com-context", "QueryInterface", 0);
    HRESULT (*thread_type)(void *, int *) = stand_in("pehost-com-context", "GetCurrentThreadType", 0);
    HRESULT (*apt_type)(void *, int *) = stand_in("pehost-com-context", "GetCurrentApartmentType", 0);
    void *info = NULL;
    CHECK(qi(token, IID_IComThreadingInfo, &info) == 0 && info == (void *)token, "IComThreadingInfo: %p", info);
    uint8_t other[16] = {1, 2, 3};
    void *none = (void *)1;
    CHECK(qi(token, other, &none) == E_NOINTERFACE && !none, "another interface: %p", none);
    int t = -1, a = -1, q = -1, a2 = -1;
    CHECK(thread_type(info, &t) == 0 && t == 0, "thread type %d, not THDTYPE_BLOCKMESSAGES", t);
    CHECK(apt_type(info, &a) == 0 && apartment(&a2, &q) == 0 && a == a2 && a == 1, "apartment %d vs %d", a, a2);
    uintptr_t again = 0;
    CHECK(token_of(&again) == 0 && again == token, "a second token");
    CHECK(token_of(NULL) == E_POINTER, "no pointer");
}

typedef struct { ULONG count; LONG lower; } bound;
static void bstrs_and_safearrays(void) {
    WCHAR *(*alloc)(const WCHAR *, UINT) = OLE(4);
    void (*free_str)(WCHAR *) = OLE(6);
    UINT (*len)(WCHAR *) = OLE(7);
    void *(*create)(WORD, UINT, const bound *) = OLE(15);
    HRESULT (*destroy)(void *) = OLE(16);
    UINT (*dims)(void *) = OLE(17);
    HRESULT (*ubound)(void *, UINT, LONG *) = OLE(19), (*lbound)(void *, UINT, LONG *) = OLE(20);
    HRESULT (*access)(void *, void **) = OLE(23);
    HRESULT (*unaccess)(void *) = OLE(24);
    HRESULT (*vartype)(void *, WORD *) = OLE(77);

    const WCHAR text[] = {'h', 0xe9, 'l', 'l', 'o', '!', 0};
    WCHAR *s = alloc(text, 5);
    uint32_t bytes;
    memcpy(&bytes, (uint8_t *)s - 4, 4);
    CHECK(s && len(s) == 5 && bytes == 10 && s[5] == 0 && !memcmp(s, text, 10), "BSTR: len %u, bytes %u", len(s), bytes);
    CHECK((uintptr_t)s % 8 == 0, "BSTR %p not 8-byte aligned", (void *)s);
    WCHAR *z = alloc(NULL, 3);
    CHECK(z && len(z) == 3 && !z[0] && !z[1] && !z[2] && !z[3], "BSTR from NULL: not zeros");
    CHECK(len(NULL) == 0, "SysStringLen(NULL)");
    free_str(s), free_str(z), free_str(NULL);

    bound b[2] = {{3, 1}, {4, -2}};  // dimension 1: 1..3; dimension 2: -2..1
    uint8_t *sa = create(3, 2, b);   // VT_I4
    CHECK(sa != NULL, "SafeArrayCreate(VT_I4) failed");
    if (!sa) return;
    WORD w;
    ULONG u, count;
    memcpy(&w, sa + 2, 2);
    memcpy(&u, sa + 4, 4);
    memcpy(&count, sa + 24, 4);
    CHECK(dims(sa) == 2 && w == 0x80 && u == 4, "cDims %u, fFeatures %#x, cbElements %u", dims(sa), w, u);
    CHECK(count == 4, "rgsabound[0] is not the last dimension (%u elements)", count);
    LONG lo = 0, hi = 0;
    CHECK(lbound(sa, 1, &lo) == 0 && ubound(sa, 1, &hi) == 0 && lo == 1 && hi == 3, "dimension 1: %d..%d", lo, hi);
    CHECK(lbound(sa, 2, &lo) == 0 && ubound(sa, 2, &hi) == 0 && lo == -2 && hi == 1, "dimension 2: %d..%d", lo, hi);
    CHECK(ubound(sa, 0, &hi) == (HRESULT)0x8002000B && ubound(sa, 3, &hi) == (HRESULT)0x8002000B, "bad dimension");
    CHECK(vartype(sa, &w) == 0 && w == 3, "vartype %u", w);
    int32_t *data = NULL;
    CHECK(access(sa, (void **)&data) == 0 && data, "SafeArrayAccessData failed");
    int zeros = 1;
    for (int i = 0; data && i < 12; i++) zeros &= data[i] == 0;
    CHECK(zeros, "elements not zeroed");
    CHECK(destroy(sa) == (HRESULT)0x8002000D, "destroyed while locked");
    CHECK(unaccess(sa) == 0 && unaccess(sa) == E_UNEXPECTED, "unlock count");
    CHECK(destroy(sa) == 0, "SafeArrayDestroy failed");

    bound one = {2, 0};
    uint8_t *strs = create(8, 1, &one);  // VT_BSTR: SafeArrayDestroy frees the strings
    memcpy(&w, strs + 2, 2);
    CHECK(strs && w == 0x180, "VT_BSTR fFeatures %#x", w);
    WCHAR **elems = NULL;
    access(strs, (void **)&elems);
    elems[0] = alloc(text, 2), elems[1] = alloc(text, 6);
    unaccess(strs);
    CHECK(destroy(strs) == 0, "SafeArrayDestroy(VT_BSTR) failed");

    CHECK(!create(13, 1, &one) && !create(12, 1, &one), "VT_UNKNOWN or VT_VARIANT accepted");
    CHECK(!create(3, 0, &one), "no dimensions accepted");
    CHECK(destroy(NULL) == 0 && dims(NULL) == 0 && vartype(NULL, &w) == E_INVALIDARG, "NULL arrays");
}

typedef struct wai {
    int flags, family, socktype, protocol;
    size_t addrlen;
    char *canonname;
    uint8_t *addr;
    struct wai *next;
} wai;
static void winsock(void) {
    int (*wsa_error)(void) = WS(111);
    ULONG (*htonl_)(ULONG) = WS(8);
    WORD (*htons_)(WORD) = WS(9);
    WORD (*ntohs_)(WORD) = WS(15);
    ULONG (*inet_addr_)(const char *) = WS(11);
    char *(*ntoa)(ULONG) = WS(12);
    int (*pton)(int, const char *, void *) = stand_in("WS2_32.dll", "inet_pton", 0);
    const char *(*ntop)(int, const void *, char *, size_t) = stand_in("WS2_32.dll", "inet_ntop", 0);
    int (*gai)(const char *, const char *, const wai *, wai **) = stand_in("WS2_32.dll", "getaddrinfo", 0);
    void (*fai)(wai *) = stand_in("WS2_32.dll", "freeaddrinfo", 0);
    int (*gni)(const uint8_t *, int, char *, DWORD, char *, DWORD, int) = stand_in("WS2_32.dll", "getnameinfo", 0);
    uint8_t *(*byaddr)(const uint8_t *, int, int) = WS(51);
    int (*hostname)(char *, int) = WS(57);
    int (*is_set)(uint64_t, const void *) = WS(151);
    uint64_t (*sock)(int, int, int) = WS(23);
    int (*conn)(uint64_t, const void *, int) = WS(4);
    int (*closes)(uint64_t) = WS(3);
    int (*sel)(int, void *, void *, void *, const void *) = WS(18);
    int (*poll_)(void *, ULONG, int) = stand_in("WS2_32.dll", "WSAPoll", 0);

    set_last_error(1234);
    CHECK(wsa_error() == 1234, "WSAGetLastError is not GetLastError: %d", wsa_error());
    CHECK(htons_(0x1234) == 0x3412 && ntohs_(0x3412) == 0x1234 && htonl_(0x01020304) == 0x04030201, "byte order");
    ULONG a = inet_addr_("1.2.3.4");
    CHECK(!memcmp(&a, "\1\2\3\4", 4), "inet_addr: %#x", a);
    CHECK(inet_addr_("") == 0xffffffffu && inet_addr_(NULL) == 0xffffffffu, "inet_addr of nothing");
    CHECK(!strcmp(ntoa(0x0100000a), "10.0.0.1"), "inet_ntoa: %s", ntoa(0x0100000a));

    uint8_t six[16] = {0};
    CHECK(pton(23, "::1", six) == 1 && six[15] == 1, "inet_pton(AF_INET6 = 23)");
    CHECK(pton(30, "::1", six) == -1 && wsa_error() == 10047, "the Mac's AF_INET6 (30) accepted");
    CHECK(pton(2, "nonsense", six) == 0, "inet_pton of nonsense");
    char text[64];
    CHECK(ntop(23, six, text, sizeof text) == text && !strcmp(text, "::1"), "inet_ntop: %s", text);
    CHECK(!ntop(2, "\x7f\0\0\1", text, 4) && wsa_error() == ERROR_INVALID_PARAMETER, "inet_ntop into 4 bytes");

    wai hints = {0x4 | 0x8, 2, 1, 0, 0, NULL, NULL, NULL};  // AI_NUMERICHOST | AI_NUMERICSERV (Windows' 8), IPv4, TCP
    wai *res = NULL;
    CHECK(gai("127.0.0.1", "80", &hints, &res) == 0 && res, "getaddrinfo(127.0.0.1, 80): %d", wsa_error());
    if (res) {
        uint16_t fam, port;
        memcpy(&fam, res->addr, 2);
        memcpy(&port, res->addr + 2, 2);
        CHECK(res->family == 2 && res->socktype == 1 && res->addrlen == 16 && fam == 2, "entry: family %d/%u len %zu",
              res->family, fam, res->addrlen);
        CHECK(port == htons_(80) && !memcmp(res->addr + 4, "\x7f\0\0\1", 4), "sockaddr_in: port %u", ntohs_(port));
        CHECK(!res->next, "more than one entry");
        fai(res);
    }
    CHECK(gai("127.0.0.1", "http", &hints, &res) != 0, "AI_NUMERICSERV (8) not passed on: 'http' resolved");
    wai hints6 = {0x4, 23, 0, 0, 0, NULL, NULL, NULL};
    res = NULL;
    CHECK(gai("::1", NULL, &hints6, &res) == 0 && res, "getaddrinfo(::1)");
    if (res) {
        uint16_t fam;
        memcpy(&fam, res->addr, 2);
        CHECK(res->family == 23 && fam == 23 && res->addrlen == 28 && res->addr[23] == 1, "IPv6 entry: %d/%u %zu",
              res->family, fam, res->addrlen);
        fai(res);
    }
    wai v4 = {0, 2, 1, 0, 0, NULL, NULL, NULL};
    res = NULL;
    CHECK(gai("localhost", NULL, &v4, &res) == 0 && res && !memcmp(res->addr + 4, "\x7f\0\0\1", 4), "localhost");
    fai(res);
    wai mac6 = {0, 30, 0, 0, 0, NULL, NULL, NULL};
    CHECK(gai("::1", NULL, &mac6, &res) == 10047 && wsa_error() == 10047, "family 30 accepted");

    uint8_t sin[16] = {2, 0, 0x01, 0xbb, 127, 0, 0, 1};  // Windows' sockaddr_in: 127.0.0.1:443
    char node[64] = "", serv[16] = "";
    CHECK(gni(sin, 16, node, sizeof node, serv, sizeof serv, 2 | 8) == 0 && !strcmp(node, "127.0.0.1") &&
              !strcmp(serv, "443"), "getnameinfo: '%s' '%s'", node, serv);
    uint8_t mac_sin[16] = {16, 2, 0x01, 0xbb, 127, 0, 0, 1};  // the Mac's layout: not a Windows family
    CHECK(gni(mac_sin, 16, node, sizeof node, NULL, 0, 2) == 10047, "a Mac sockaddr accepted");
    CHECK(gni(sin, 8, node, sizeof node, NULL, 0, 2) == 10014, "a short sockaddr accepted");

    uint8_t *he = byaddr((const uint8_t *)"\x7f\0\0\1", 4, 2);
    CHECK(he != NULL, "gethostbyaddr(127.0.0.1): %d", wsa_error());
    if (he) {
        char *name, **addrs;
        short type, length;
        memcpy(&name, he, 8);
        memcpy(&type, he + 16, 2);
        memcpy(&length, he + 18, 2);
        memcpy(&addrs, he + 24, 8);
        CHECK(name && *name && type == 2 && length == 4, "hostent: '%s' %d %d", name ? name : "", type, length);
        CHECK(addrs && addrs[0] && !memcmp(addrs[0], "\x7f\0\0\1", 4) && !addrs[1], "h_addr_list");
    }

    char mine[256], theirs[256];
    gethostname(mine, sizeof mine);
    CHECK(hostname(theirs, sizeof theirs) == 0 && !strcmp(mine, theirs), "gethostname: '%s'", theirs);
    CHECK(hostname(theirs, 1) == -1 && wsa_error() == 10014, "gethostname into 1 byte");

    struct { uint32_t count; uint64_t fds[2]; } set = {2, {5, 9}};
    CHECK(is_set(9, &set) && !is_set(7, &set), "__WSAFDIsSet");

    CHECK(sock(2, 1, 6) == ~(uint64_t)0 && wsa_error() == 10050, "socket(): WSAENETDOWN, not %d", wsa_error());
    CHECK(conn(~(uint64_t)0, sin, 16) == -1 && wsa_error() == 10038, "connect: %d", wsa_error());
    CHECK(closes(~(uint64_t)0) == -1 && wsa_error() == 10038, "closesocket: %d", wsa_error());
    struct { uint32_t count; uint64_t fds[1]; } empty = {0, {0}};
    CHECK(sel(0, &empty, NULL, NULL, NULL) == -1 && wsa_error() == 10022, "select on nothing: %d", wsa_error());
    CHECK(sel(0, &set, NULL, NULL, NULL) == -1 && wsa_error() == 10038, "select on sockets: %d", wsa_error());
    struct { uint64_t fd; short events, revents; } pfd = {5, 0x100, 0};
    CHECK(poll_(&pfd, 1, 0) == -1 && wsa_error() == 10022, "WSAPoll: %d", wsa_error());
}

int main(void) {
    static uint8_t image[16];
    ph_game.base = image, ph_game.path = "/Game/GameAssembly.dll";  // no DLL is loaded: a module to ask about
    ph_teb_global_init();
    ph_files_init();
    ph_adopt_thread();  // a TEB for this thread: the last error lives there
    last_error = stand_in("KERNEL32.dll", "GetLastError", 0);
    set_last_error = stand_in("KERNEL32.dll", "SetLastError", 0);
    names_and_version();
    crypto();
    pipes();
    com_context();
    bstrs_and_safearrays();
    winsock();
    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
