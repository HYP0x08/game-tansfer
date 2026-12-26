// OLEAUT32 (imports by ordinal): BSTRs (Marshal.StringToBSTR, [MarshalAs(UnmanagedType.BStr)]) and SAFEARRAYs of plain
// data or BSTRs (COM interop's arrays), both laid out as on Windows. SafeArrayCreate refuses element types holding COM
// objects or VARIANTs (no COM object exists here), and logs that; every SAFEARRAY here is SafeArrayCreate's.
#include "pehost.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// ---- BSTR ----------------------------------------------------------------------------------------------------------
// UTF-16 code units after their length in bytes (32 bits) and before a NUL. The allocation starts 16 bytes before the
// string, so the string is as aligned as malloc's memory.
typedef WCHAR *BSTR;
#define BSTR_HEADER 16

// `s` not given: zeros
WIN_ORD("OLEAUT32.dll", 4, BSTR, SysAllocStringLen, const WCHAR *s, UINT len) {
    if (len > (UINT32_MAX - 2) / 2) return NULL;
    uint32_t bytes = len * 2;
    uint8_t *p = malloc(BSTR_HEADER + (size_t)bytes + 2);
    if (!p) return NULL;
    memcpy(p + BSTR_HEADER - 4, &bytes, 4);
    BSTR b = (BSTR)(p + BSTR_HEADER);
    if (s) memcpy(b, s, bytes);
    else memset(b, 0, bytes);
    b[len] = 0;
    return b;
}
WIN_ORD("OLEAUT32.dll", 6, void, SysFreeString, BSTR b) {
    if (b) free((uint8_t *)b - BSTR_HEADER);
}
WIN_ORD("OLEAUT32.dll", 7, UINT, SysStringLen, BSTR b) {
    if (!b) return 0;
    uint32_t bytes;
    memcpy(&bytes, (uint8_t *)b - 4, 4);
    return bytes / 2;
}

// ---- SAFEARRAY -----------------------------------------------------------------------------------------------------
typedef struct {
    ULONG count;
    LONG lower;
} SAFEARRAYBOUND;
typedef struct {
    WORD dims, features;
    ULONG element_size, locks;
    void *data;
    SAFEARRAYBOUND bounds[];  // the last dimension first, as Windows keeps them
} SAFEARRAY;
#define FADF_HAVEVARTYPE 0x80
#define FADF_BSTR 0x100
#define SA_HEADER 16  // before the descriptor; its last 4 bytes hold the element VARTYPE (FADF_HAVEVARTYPE), as Windows
#define DISP_E_BADINDEX ((HRESULT)0x8002000B)
#define DISP_E_ARRAYISLOCKED ((HRESULT)0x8002000D)
#define VT_BSTR 8

static ULONG element_size(WORD vt) {
    switch (vt) {
    case 16: case 17: return 1;          // VT_I1, VT_UI1
    case 2: case 11: case 18: return 2;  // VT_I2, VT_BOOL, VT_UI2
    case 3: case 4: case 10: case 19: case 22: case 23: return 4;  // VT_I4, VT_R4, VT_ERROR, VT_UI4, VT_INT, VT_UINT
    case 5: case 6: case 7: case 20: case 21: return 8;            // VT_R8, VT_CY, VT_DATE, VT_I8, VT_UI8
    case VT_BSTR: return sizeof(BSTR);
    case 14: return 16;  // VT_DECIMAL
    default: return 0;
    }
}

static uint64_t element_count(const SAFEARRAY *sa) {
    uint64_t n = 1;
    for (WORD i = 0; i < sa->dims; i++) n *= sa->bounds[i].count;
    return n;
}

// Zeroed elements, as on Windows
WIN_ORD("OLEAUT32.dll", 15, SAFEARRAY *, SafeArrayCreate, WORD vt, UINT dims, const SAFEARRAYBOUND *bounds) {
    ULONG size = element_size(vt);
    if (!size) {
        if (vt == 9 || vt == 12 || vt == 13 || vt == 36)  // VT_DISPATCH, VT_VARIANT, VT_UNKNOWN, VT_RECORD
            ph_log("SafeArrayCreate: element type %u holds COM objects or VARIANTs, which pehost has none of", vt);
        return NULL;
    }
    if (!bounds || !dims || dims > 0xffff) return NULL;
    uint64_t total = size;
    for (UINT i = 0; i < dims; i++) {
        if (bounds[i].count && total > (uint64_t)PTRDIFF_MAX / bounds[i].count) return NULL;
        total *= bounds[i].count;
    }
    uint8_t *p = calloc(1, SA_HEADER + sizeof(SAFEARRAY) + dims * sizeof(SAFEARRAYBOUND));
    void *data = calloc(1, total ? (size_t)total : 1);
    if (!p || !data) {
        free(p), free(data);
        return NULL;
    }
    DWORD vt32 = vt;
    memcpy(p + SA_HEADER - 4, &vt32, 4);
    SAFEARRAY *sa = (SAFEARRAY *)(p + SA_HEADER);
    sa->dims = (WORD)dims;
    sa->features = FADF_HAVEVARTYPE | (vt == VT_BSTR ? FADF_BSTR : 0);
    sa->element_size = size;
    sa->data = data;
    for (UINT i = 0; i < dims; i++) sa->bounds[i] = bounds[dims - 1 - i];
    return sa;
}

// Frees the array's BSTRs with it
WIN_ORD("OLEAUT32.dll", 16, HRESULT, SafeArrayDestroy, SAFEARRAY *sa) {
    if (!sa) return 0;
    if (__atomic_load_n(&sa->locks, __ATOMIC_ACQUIRE)) return DISP_E_ARRAYISLOCKED;
    if (sa->features & FADF_BSTR)
        for (uint64_t i = 0, n = element_count(sa); i < n; i++) w_SysFreeString(((BSTR *)sa->data)[i]);
    free(sa->data);
    free((uint8_t *)sa - SA_HEADER);
    return 0;
}

WIN_ORD("OLEAUT32.dll", 17, UINT, SafeArrayGetDim, SAFEARRAY *sa) { return sa ? sa->dims : 0; }

// dim counts from 1, the first dimension given to SafeArrayCreate
static HRESULT bound(const SAFEARRAY *sa, UINT dim, const SAFEARRAYBOUND **out) {
    if (!sa) return E_INVALIDARG;
    if (dim < 1 || dim > sa->dims) return DISP_E_BADINDEX;
    *out = &sa->bounds[sa->dims - dim];
    return 0;
}
WIN_ORD("OLEAUT32.dll", 19, HRESULT, SafeArrayGetUBound, SAFEARRAY *sa, UINT dim, LONG *upper) {
    const SAFEARRAYBOUND *b;
    HRESULT r = upper ? bound(sa, dim, &b) : E_INVALIDARG;
    if (!r) *upper = (LONG)(b->lower + (int64_t)b->count - 1);
    return r;
}
WIN_ORD("OLEAUT32.dll", 20, HRESULT, SafeArrayGetLBound, SAFEARRAY *sa, UINT dim, LONG *lower) {
    const SAFEARRAYBOUND *b;
    HRESULT r = lower ? bound(sa, dim, &b) : E_INVALIDARG;
    if (!r) *lower = b->lower;
    return r;
}

// Each access locks the array (at most 65535 at once) until its SafeArrayUnaccessData; a locked array is not destroyed.
WIN_ORD("OLEAUT32.dll", 23, HRESULT, SafeArrayAccessData, SAFEARRAY *sa, void **data) {
    if (!sa || !data) return E_INVALIDARG;
    if (__atomic_add_fetch(&sa->locks, 1, __ATOMIC_ACQ_REL) > 0xffff) {
        __atomic_sub_fetch(&sa->locks, 1, __ATOMIC_ACQ_REL);
        *data = NULL;
        return E_UNEXPECTED;
    }
    *data = sa->data;
    return 0;
}
WIN_ORD("OLEAUT32.dll", 24, HRESULT, SafeArrayUnaccessData, SAFEARRAY *sa) {
    if (!sa) return E_INVALIDARG;
    ULONG n = __atomic_load_n(&sa->locks, __ATOMIC_ACQUIRE);
    do {
        if (!n) return E_UNEXPECTED;
    } while (!__atomic_compare_exchange_n(&sa->locks, &n, n - 1, true, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE));
    return 0;
}

WIN_ORD("OLEAUT32.dll", 77, HRESULT, SafeArrayGetVartype, SAFEARRAY *sa, WORD *vt) {
    if (!sa || !vt || !(sa->features & FADF_HAVEVARTYPE)) return E_INVALIDARG;
    DWORD v;
    memcpy(&v, (uint8_t *)sa - 4, 4);
    *vt = (WORD)v;
    return 0;
}

#if PH_NATIVE
#include "bridges/oleaut32.inc"  // generated by tools/gen_bridges.py
#endif
