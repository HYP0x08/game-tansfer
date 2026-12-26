// WS2_32, Windows sockets (most imports by ordinal). What needs no socket is real: byte order, addresses as text
// (inet_*), host and service names (getaddrinfo, getnameinfo, gethostbyaddr, gethostname) and __WSAFDIsSet. Sockets
// themselves are not here yet: socket() fails as on a machine whose network is down (WSAENETDOWN, logged once), which
// the game's runtime handles (Socket throws a SocketException), so the calls taking a SOCKET are only ever given one
// that isn't (WSAENOTSOCK). WSAGetLastError is GetLastError, as on Windows.
#include "pehost.h"

#include <arpa/inet.h>
#include <limits.h>
#include <netdb.h>
#include <netinet/in.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

typedef uint64_t SOCKET;
#define INVALID_SOCKET (~(SOCKET)0)
#define SOCKET_ERROR (-1)

#define WSA_NOT_ENOUGH_MEMORY 8
#define WSAEFAULT 10014
#define WSAEINVAL 10022
#define WSAENOTSOCK 10038
#define WSAESOCKTNOSUPPORT 10044
#define WSAEAFNOSUPPORT 10047
#define WSAENETDOWN 10050
#define WSATYPE_NOT_FOUND 10109
#define WSAHOST_NOT_FOUND 11001
#define WSATRY_AGAIN 11002
#define WSANO_RECOVERY 11003

// Address families: AF_INET is 2 on both; Windows' AF_INET6 is 23, the Mac's 30
#define WIN_AF_INET 2
#define WIN_AF_INET6 23

static int ws_fail(int error) {
    ph_set_last_error((DWORD)error);
    return SOCKET_ERROR;
}
static int ws_error(int error) {  // getaddrinfo and getnameinfo return their error, and set it
    ph_set_last_error((DWORD)error);
    return error;
}

WIN_ORD("WS2_32.dll", 115, int, WSAStartup, WORD version, uint8_t *data) {
    memset(data, 0, 408);
    WORD high = 0x0202;
    memcpy(data, &version, 2);
    memcpy(data + 2, &high, 2);
    return 0;
}
WIN_ORD("WS2_32.dll", 116, int, WSACleanup, void) { return 0; }
WIN_ORD("WS2_32.dll", 111, int, WSAGetLastError, void) { return (int)ph_get_last_error(); }

// ---- byte order and addresses as text ------------------------------------------------------------------------------
WIN_ORD("WS2_32.dll", 8, ULONG, ws_htonl, ULONG x) { return htonl(x); }
WIN_ORD("WS2_32.dll", 9, WORD, ws_htons, WORD x) { return htons(x); }
WIN_ORD("WS2_32.dll", 14, ULONG, ws_ntohl, ULONG x) { return ntohl(x); }
WIN_ORD("WS2_32.dll", 15, WORD, ws_ntohs, WORD x) { return ntohs(x); }

WIN_ORD("WS2_32.dll", 11, ULONG, ws_inet_addr, const char *text) {
    return text && *text ? inet_addr(text) : INADDR_NONE;  // Windows: INADDR_NONE for NULL and ""
}
// The in_addr comes by value; the text is the calling thread's until its next call, as on Windows.
WIN_ORD("WS2_32.dll", 12, char *, ws_inet_ntoa, ULONG addr) {
    static __thread char text[16];
    const uint8_t *b = (const uint8_t *)&addr;
    snprintf(text, sizeof text, "%u.%u.%u.%u", b[0], b[1], b[2], b[3]);
    return text;
}

static int mac_family(int family) {
    return family == WIN_AF_INET ? AF_INET : family == WIN_AF_INET6 ? AF_INET6 : -1;
}
static int win_family(int family) {
    return family == AF_INET ? WIN_AF_INET : family == AF_INET6 ? WIN_AF_INET6 : -1;
}

WIN("WS2_32.dll", int, inet_pton, int family, const char *text, void *addr) {
    int f = mac_family(family);
    if (f < 0) return ws_fail(WSAEAFNOSUPPORT);
    if (!text || !addr) return ws_fail(WSAEFAULT);
    return inet_pton(f, text, addr);  // 1, or 0: not an address of that family
}
WIN("WS2_32.dll", const char *, inet_ntop, int family, const void *addr, char *text, size_t size) {
    int f = mac_family(family);
    if (f < 0) { ws_fail(WSAEAFNOSUPPORT); return NULL; }
    // a missing buffer, or one too small for the text: WSA_INVALID_PARAMETER
    if (!addr || !text || !size || !inet_ntop(f, addr, text, (socklen_t)(size > INT_MAX ? INT_MAX : size))) {
        ws_fail(ERROR_INVALID_PARAMETER);
        return NULL;
    }
    return text;
}

// ---- host and service names ----------------------------------------------------------------------------------------
// The Mac's host name as it is, as Dns.GetHostName gives it on the Mac.
WIN_ORD("WS2_32.dll", 57, int, ws_gethostname, char *name, int len) {
    char host[256];
    if (gethostname(host, sizeof host)) return ws_fail(WSAENETDOWN);
    host[sizeof host - 1] = 0;
    size_t n = strlen(host);
    if (!name || len < 0 || (size_t)len <= n) return ws_fail(WSAEFAULT);
    memcpy(name, host, n + 1);
    return 0;
}

static int eai_to_wsa(int e) {
    switch (e) {
    case EAI_AGAIN: return WSATRY_AGAIN;
    case EAI_BADFLAGS: return WSAEINVAL;
    case EAI_FAMILY: return WSAEAFNOSUPPORT;
    case EAI_MEMORY: return WSA_NOT_ENOUGH_MEMORY;
    case EAI_NONAME: return WSAHOST_NOT_FOUND;
#if defined(EAI_NODATA) && EAI_NODATA != EAI_NONAME
    case EAI_NODATA: return WSAHOST_NOT_FOUND;  // Windows' EAI_NODATA is EAI_NONAME
#endif
    case EAI_SERVICE: return WSATYPE_NOT_FOUND;
    case EAI_SOCKTYPE: return WSAESOCKTNOSUPPORT;
    case EAI_OVERFLOW: return WSAEFAULT;  // getnameinfo: a buffer too small
    default: return WSANO_RECOVERY;       // EAI_FAIL, EAI_SYSTEM
    }
}

// Windows' sockaddr starts with a 16-bit family, the Mac's with a length byte and an 8-bit family; the rest of
// sockaddr_in (16 bytes) and sockaddr_in6 (28) is laid out alike. Socket types and protocols have the same numbers.
static void sockaddr_to_win(const struct sockaddr *sa, socklen_t len, uint8_t *out) {
    memcpy(out, sa, len);
    uint16_t f = (uint16_t)win_family(sa->sa_family);
    memcpy(out, &f, 2);
}
static int sockaddr_from_win(const uint8_t *in, int len, struct sockaddr_storage *out, socklen_t *outlen) {
    if (len < 2) return WSAEFAULT;
    uint16_t f;
    memcpy(&f, in, 2);
    size_t need = f == WIN_AF_INET ? sizeof(struct sockaddr_in) : f == WIN_AF_INET6 ? sizeof(struct sockaddr_in6) : 0;
    if (!need) return WSAEAFNOSUPPORT;
    if ((size_t)len < need) return WSAEFAULT;
    memset(out, 0, sizeof *out);
    memcpy(out, in, need);
    out->ss_len = (uint8_t)need;
    out->ss_family = (sa_family_t)mac_family(f);
    *outlen = (socklen_t)need;
    return 0;
}

// ADDRINFOA. Its flags: Windows' AI_NUMERICSERV is 8 (the Mac's 0x1000); the others in this table are the same bits.
// Windows-only ones (AI_FQDN, AI_RETURN_PREFERRED_NAMES, ...) are dropped.
typedef struct win_addrinfo {
    int flags, family, socktype, protocol;
    size_t addrlen;
    char *canonname;
    void *addr;
    struct win_addrinfo *next;
} win_addrinfo;
static const struct { int win, mac; } flag_map[] = {{0x1, AI_PASSIVE},  {0x2, AI_CANONNAME},   {0x4, AI_NUMERICHOST},
                                                    {0x8, AI_NUMERICSERV}, {0x100, AI_ALL}, {0x400, AI_ADDRCONFIG},
                                                    {0x800, AI_V4MAPPED}};
static int flags_to(int flags, bool to_mac) {
    int out = 0;
    for (size_t i = 0; i < sizeof flag_map / sizeof *flag_map; i++)
        if (flags & (to_mac ? flag_map[i].win : flag_map[i].mac)) out |= to_mac ? flag_map[i].mac : flag_map[i].win;
    return out;
}

// The Mac's answer repacked: each entry one allocation (the entry, its sockaddr, its canonical name), IPv4 and IPv6
// only. freeaddrinfo frees these.
WIN("WS2_32.dll", int, getaddrinfo, const char *node, const char *service, const win_addrinfo *hints,
    win_addrinfo **result) {
    if (!result) return ws_error(WSAEINVAL);
    *result = NULL;
    struct addrinfo h = {0}, *found = NULL;
    if (hints) {
        int f = hints->family ? mac_family(hints->family) : AF_UNSPEC;
        if (f < 0) return ws_error(WSAEAFNOSUPPORT);
        h.ai_family = f;
        h.ai_socktype = hints->socktype;
        h.ai_protocol = hints->protocol;
        h.ai_flags = flags_to(hints->flags, true);
    }
    int e = getaddrinfo(node, service, hints ? &h : NULL, &found);
    if (e) return ws_error(eai_to_wsa(e));
    win_addrinfo *head = NULL, **tail = &head;
    for (struct addrinfo *a = found; a; a = a->ai_next) {
        int f = win_family(a->ai_family);
        if (f < 0 || !a->ai_addr) continue;
        size_t canon = a->ai_canonname ? strlen(a->ai_canonname) + 1 : 0;
        win_addrinfo *w = calloc(1, sizeof *w + a->ai_addrlen + canon);
        if (!w) {
            freeaddrinfo(found);
            for (win_addrinfo *next; head; head = next) next = head->next, free(head);
            return ws_error(WSA_NOT_ENOUGH_MEMORY);
        }
        w->flags = flags_to(a->ai_flags, false);
        w->family = f, w->socktype = a->ai_socktype, w->protocol = a->ai_protocol;
        w->addrlen = a->ai_addrlen;
        w->addr = w + 1;
        sockaddr_to_win(a->ai_addr, a->ai_addrlen, w->addr);
        if (canon) w->canonname = memcpy((char *)w->addr + a->ai_addrlen, a->ai_canonname, canon);
        *tail = w;
        tail = &w->next;
    }
    freeaddrinfo(found);
    if (!head) return ws_error(WSAHOST_NOT_FOUND);
    *result = head;
    return 0;
}
WIN("WS2_32.dll", void, freeaddrinfo, win_addrinfo *ai) {
    for (win_addrinfo *next; ai; ai = next) next = ai->next, free(ai);
}

// NI_* flags are the same bits on both.
WIN("WS2_32.dll", int, getnameinfo, const uint8_t *sa, int salen, char *host, DWORD hostlen, char *serv,
    DWORD servlen, int flags) {
    struct sockaddr_storage ss;
    socklen_t len;
    if (!sa) return ws_error(WSAEFAULT);
    int bad = sockaddr_from_win(sa, salen, &ss, &len);
    if (bad) return ws_error(bad);
    int e = getnameinfo((struct sockaddr *)&ss, len, host, host ? hostlen : 0, serv, serv ? servlen : 0, flags);
    return e ? ws_error(eai_to_wsa(e)) : 0;
}

// Windows' hostent (h_addrtype and h_length are shorts), the calling thread's until its next call, as on Windows.
typedef struct {
    char *name;
    char **aliases;
    short addrtype, length;
    char **addr_list;
} win_hostent;
WIN_ORD("WS2_32.dll", 51, win_hostent *, ws_gethostbyaddr, const uint8_t *addr, int len, int type) {
    static __thread struct {
        win_hostent h;
        char *aliases[1], *addrs[2];
        uint8_t addr[16];
        char name[NI_MAXHOST];
    } out;
    struct sockaddr_storage ss = {0};
    socklen_t sl;
    int need = type == WIN_AF_INET ? 4 : type == WIN_AF_INET6 ? 16 : 0;
    if (!need) { ws_fail(WSAEAFNOSUPPORT); return NULL; }
    if (!addr || len < need) { ws_fail(WSAEFAULT); return NULL; }
    if (type == WIN_AF_INET) {
        struct sockaddr_in *s = (struct sockaddr_in *)&ss;
        s->sin_len = sizeof *s, s->sin_family = AF_INET;
        memcpy(&s->sin_addr, addr, 4);
        sl = sizeof *s;
    } else {
        struct sockaddr_in6 *s = (struct sockaddr_in6 *)&ss;
        s->sin6_len = sizeof *s, s->sin6_family = AF_INET6;
        memcpy(&s->sin6_addr, addr, 16);
        sl = sizeof *s;
    }
    int e = getnameinfo((struct sockaddr *)&ss, sl, out.name, sizeof out.name, NULL, 0, NI_NAMEREQD);
    if (e) { ws_fail(eai_to_wsa(e)); return NULL; }
    memcpy(out.addr, addr, (size_t)need);
    out.aliases[0] = NULL;
    out.addrs[0] = (char *)out.addr, out.addrs[1] = NULL;
    out.h = (win_hostent){out.name, out.aliases, (short)type, (short)need, out.addrs};
    return &out.h;
}

// fd_set: a count, then that many SOCKETs (FD_SETSIZE is the program's own, so no bound is assumed here)
typedef struct {
    uint32_t count;
    SOCKET fds[];
} win_fd_set;
WIN_ORD("WS2_32.dll", 151, int, ws_WSAFDIsSet, SOCKET s, const win_fd_set *set) {
    for (uint32_t i = 0; i < set->count; i++)
        if (set->fds[i] == s) return 1;
    return 0;
}

// ---- sockets: none yet ---------------------------------------------------------------------------------------------
WIN_ORD("WS2_32.dll", 23, SOCKET, ws_socket, int family, int type, int protocol) {
    static atomic_flag logged = ATOMIC_FLAG_INIT;
    if (!atomic_flag_test_and_set(&logged))
        ph_log("socket(%d, %d, %d): pehost has no sockets yet, so it answers that the network is down", family, type,
               protocol);
    ws_fail(WSAENETDOWN);
    return INVALID_SOCKET;
}

static int not_a_socket(void) { return ws_fail(WSAENOTSOCK); }
WIN_ORD("WS2_32.dll", 1, SOCKET, ws_accept, SOCKET s, void *addr, int *len) {
    (void)s, (void)addr, (void)len;
    not_a_socket();
    return INVALID_SOCKET;
}
WIN_ORD("WS2_32.dll", 2, int, ws_bind, SOCKET s, const void *addr, int len) {
    (void)s, (void)addr, (void)len;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 3, int, ws_closesocket, SOCKET s) {
    (void)s;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 4, int, ws_connect, SOCKET s, const void *addr, int len) {
    (void)s, (void)addr, (void)len;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 5, int, ws_getpeername, SOCKET s, void *addr, int *len) {
    (void)s, (void)addr, (void)len;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 6, int, ws_getsockname, SOCKET s, void *addr, int *len) {
    (void)s, (void)addr, (void)len;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 7, int, ws_getsockopt, SOCKET s, int level, int name, char *value, int *len) {
    (void)s, (void)level, (void)name, (void)value, (void)len;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 10, int, ws_ioctlsocket, SOCKET s, LONG cmd, ULONG *arg) {
    (void)s, (void)cmd, (void)arg;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 13, int, ws_listen, SOCKET s, int backlog) {
    (void)s, (void)backlog;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 17, int, ws_recvfrom, SOCKET s, char *buf, int len, int flags, void *from, int *fromlen) {
    (void)s, (void)buf, (void)len, (void)flags, (void)from, (void)fromlen;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 19, int, ws_send, SOCKET s, const char *buf, int len, int flags) {
    (void)s, (void)buf, (void)len, (void)flags;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 21, int, ws_setsockopt, SOCKET s, int level, int name, const char *value, int len) {
    (void)s, (void)level, (void)name, (void)value, (void)len;
    return not_a_socket();
}
WIN_ORD("WS2_32.dll", 22, int, ws_shutdown, SOCKET s, int how) {
    (void)s, (void)how;
    return not_a_socket();
}
WIN("WS2_32.dll", int, WSAIoctl, SOCKET s, DWORD code, void *in, DWORD inlen, void *out, DWORD outlen,
    DWORD *returned, void *overlapped, void *completion) {
    (void)s, (void)code, (void)in, (void)inlen, (void)out, (void)outlen, (void)returned, (void)overlapped;
    (void)completion;
    return not_a_socket();
}
WIN("WS2_32.dll", int, WSASend, SOCKET s, void *buffers, DWORD count, DWORD *sent, DWORD flags, void *overlapped,
    void *completion) {
    (void)s, (void)buffers, (void)count, (void)sent, (void)flags, (void)overlapped, (void)completion;
    return not_a_socket();
}
WIN("WS2_32.dll", int, WSARecv, SOCKET s, void *buffers, DWORD count, DWORD *received, DWORD *flags,
    void *overlapped, void *completion) {
    (void)s, (void)buffers, (void)count, (void)received, (void)flags, (void)overlapped, (void)completion;
    return not_a_socket();
}
// A set with any socket in it holds one that isn't; all empty is WSAEINVAL on Windows (select is no sleep there).
WIN_ORD("WS2_32.dll", 18, int, ws_select, int nfds, win_fd_set *rd, win_fd_set *wr, win_fd_set *ex,
        const void *timeout) {
    (void)nfds, (void)timeout;
    if ((rd && rd->count) || (wr && wr->count) || (ex && ex->count)) return not_a_socket();
    return ws_fail(WSAEINVAL);
}
// Windows: WSAEINVAL when none of the sockets asked about is valid, which here none can be.
WIN("WS2_32.dll", int, WSAPoll, void *fds, ULONG n, int timeout) {
    (void)fds, (void)n, (void)timeout;
    return ws_fail(WSAEINVAL);
}

#if PH_NATIVE
#include "bridges/ws2_32.inc"  // generated by tools/gen_bridges.py
#endif
