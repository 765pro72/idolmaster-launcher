/* Offline Picture Book MV casting. Replace the models for each configured slot
   while leaving the original song, motion, timeline, and actor props intact. */
#include <wchar.h>
#include "MinHook.h"

static void *(*cast_domain_get)(void);
static const void **(*cast_get_assemblies)(void *, size_t *);
static const void *(*cast_get_image)(const void *);
static void *(*cast_find_class)(const void *, const char *, const char *);
static void *(*cast_get_class)(void *);
static void *(*cast_get_parent)(void *);
static void *(*cast_find_field)(void *, const char *);
static void (*cast_read)(void *, void *, void *);
static const void *(*cast_find_method)(void *, const char *, int);
static void *(*cast_invoke)(const void *, void *, void **, void **);
static void *(*cast_new)(void *);
static void *(*cast_string)(const char *);
static const wchar_t *(*cast_chars)(void *);
static int32_t (*cast_length)(void *);
static void *(*cast_unbox)(void *);
static void *(*cast_original)(void *, void *, void *, int32_t, const void *);

static void *cast_field(void *obj, const char *name)
{
    for (void *cls = obj ? cast_get_class(obj) : NULL; cls; cls = cast_get_parent(cls)) {
        void *field = cast_find_field(cls, name);
        if (field) return field;
    }
    return NULL;
}

static void *cast_ref(void *obj, const char *name)
{
    void *out = NULL, *field = cast_field(obj, name);
    if (field) cast_read(obj, field, &out);
    return out;
}

static void *cast_call(void *obj, const char *name, int nargs, void **args, BOOL *ok)
{
    *ok = FALSE;
    for (void *cls = obj ? cast_get_class(obj) : NULL; cls; cls = cast_get_parent(cls)) {
        const void *method = cast_find_method(cls, name, nargs);
        if (!method) continue;
        void *error = NULL, *result = cast_invoke(method, obj, args, &error);
        *ok = error == NULL;
        return result;
    }
    return NULL;
}

static int cast_part(const wchar_t *value, int length)
{
    static const wchar_t *ends[] = {L"_body", L"_face", L"_hair"};
    if (!value || length < 14 || wmemcmp(value, L"mdl_chr_", 8)) return -1;
    for (int i = 0; i < 3; i++)
        if (!wmemcmp(value + length - 5, ends[i], 5)) return i;
    return -1;
}

static BOOL cast_read_selection(FILE *f, char paths[3][128], char target[5], int *slot, BOOL *named)
{
    static const char *parts[] = {"_body", "_face", "_hair"};
    target[0] = 0;
    *slot = 0;
    *named = FALSE;
    if (!fgets(paths[0], 128, f)) return FALSE;
    if (!strncmp(paths[0], "slot:", 5) || !strncmp(paths[0], "target:", 7)) {
        size_t n = strcspn(paths[0], "\r\n");
        if (paths[0][n] == 0) return FALSE;
        if (paths[0][0] == 's') {
            if ((n != 7 && n != 11) || paths[0][5] < '1' || paths[0][5] > '5' || paths[0][6] != ':')
                return FALSE;
            *slot = paths[0][5] - '1';
            *named = n == 11;
        } else if (n != 11) return FALSE;
        for (size_t k = 7; k < n; k++) {
            char ch = paths[0][k];
            if (!((ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9'))) return FALSE;
        }
        if (n == 11) {
            memcpy(target, paths[0] + 7, 4);
            target[4] = 0;
        }
        if (!fgets(paths[0], 128, f)) return FALSE;
    }
    for (int i = 0; i < 3; i++) {
        if (i > 0 && !fgets(paths[i], 128, f)) return FALSE;
        size_t n = strcspn(paths[i], "\r\n");
        if (paths[i][n] == 0 || n < 14 || strncmp(paths[i], "mdl_chr_", 8) ||
            strncmp(paths[i] + n - 5, parts[i], 5)) return FALSE;
        for (size_t k = 8; k < n - 5; k++) {
            char ch = paths[i][k];
            if (!((ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') || ch == '-')) return FALSE;
        }
        paths[i][n] = 0;
    }
    return TRUE;
}

static BOOL cast_face_matches(const wchar_t *face, int length, const char target[5])
{
    if (!target[0]) return TRUE;
    if (cast_part(face, length) != 1 || face[12] != L'-') return FALSE;
    for (size_t i = 0; i < 4; i++)
        if (face[8 + i] != (wchar_t)target[i]) return FALSE;
    return TRUE;
}

static BOOL cast_load(int32_t index, const wchar_t *face, int length, char paths[3][128], char target[5])
{
    WCHAR path[32768];
    DWORD path_length = GetEnvironmentVariableW(L"GKM_LIVE_CAST_SELECTION", path, ARRAYSIZE(path));
    if (!path_length || path_length >= ARRAYSIZE(path)) return FALSE;
    FILE *f = _wfopen(path, L"rb");
    if (!f) return FALSE;
    int priority = 0;
    int slot;
    BOOL named;
    char rule_paths[3][128] = {{0}}, rule_target[5] = {0};
    for (int i = 0; i < 5 && cast_read_selection(f, rule_paths, rule_target, &slot, &named); i++) {
        if (!cast_face_matches(face, length, rule_target)) continue;
        if (!named && slot != index) continue;
        /* Some duets load actors in a different order than the roster. */
        int rank = named ? (slot == index ? 3 : 2) : 1;
        if (rank <= priority) continue;
        memcpy(paths, rule_paths, sizeof(rule_paths));
        memcpy(target, rule_target, sizeof(rule_target));
        priority = rank;
        if (priority == 3) break;
    }
    fclose(f);
    return priority != 0;
}

static BOOL cast_picture_book(void *presenter)
{
    void *helper = cast_ref(presenter, "_modelHelper");
    void *model = cast_ref(helper, "_model");
    void *fixed = cast_ref(model, "<FixedData>k__BackingField");
    void *field = cast_field(fixed, "<LiveFromType>k__BackingField");
    int32_t mode = 0;
    if (field) cast_read(fixed, field, &mode);
    return mode == 2 || mode == 3; /* PictureBook / RosterLive */
}

static void *cast_original_face(void *descriptor)
{
    void *assets = cast_ref(descriptor, "_assets");
    BOOL ok;
    void *count_result = cast_call(assets, "get_Count", 0, NULL, &ok);
    if (!ok || !count_result) return NULL;
    int count = *(int32_t *)cast_unbox(count_result);
    if (count < 3 || count > 48) return NULL;
    for (int32_t i = 0; i < count; i++) {
        void *args[] = {&i};
        void *asset = cast_call(assets, "get_Item", 1, args, &ok);
        if (!ok) return NULL;
        if (asset && cast_part(cast_chars(asset), cast_length(asset)) == 1) return asset;
    }
    return NULL;
}

static void *cast_replace(void *descriptor, char paths[3][128], const char target[5])
{
    void *assets = cast_ref(descriptor, "_assets");
    if (!assets) return NULL;
    BOOL ok;
    void *count_result = cast_call(assets, "get_Count", 0, NULL, &ok);
    if (!ok || !count_result) return NULL;
    int count = *(int32_t *)cast_unbox(count_result);
    if (count < 3 || count > 48) return NULL;
    void *clone = cast_call(descriptor, "MemberwiseClone", 0, NULL, &ok);
    if (!ok || !clone) return NULL;
    void *updated = cast_new(cast_get_class(assets));
    if (!updated) return NULL;
    cast_call(updated, ".ctor", 0, NULL, &ok);
    if (!ok) return NULL;
    unsigned replaced = 0;
    for (int32_t i = 0; i < count; i++) {
        void *get_args[] = {&i};
        void *asset = cast_call(assets, "get_Item", 1, get_args, &ok);
        if (!ok) return NULL;
        const wchar_t *name = asset ? cast_chars(asset) : NULL;
        int length = asset ? cast_length(asset) : 0;
        int part = cast_part(name, length);
        if (part >= 0) {
            if (replaced & (1u << part)) return NULL;
            /* The original face identifies the idol even if their costume has another owner. */
            if (part == 1) {
                if (!cast_face_matches(name, length, target)) return NULL;
            }
            asset = cast_string(paths[part]);
            if (!asset) return NULL;
            replaced |= 1u << part;
        }
        void *add_args[] = {asset};
        cast_call(updated, "Add", 1, add_args, &ok);
        if (!ok) return NULL;
    }
    if (replaced != 7) return NULL;
    void *set_args[] = {updated};
    cast_call(clone, "set_assets", 1, set_args, &ok);
    if (!ok || cast_ref(clone, "_assets") != updated) return NULL;
    return clone;
}

/* Windows x64 returns the large managed ValueTuple via argument one. Keep
   the original return storage and pass all hidden arguments through. */
static void *cast_select(void *result, void *presenter, void *descriptor, int32_t index, const void *method)
{
    char paths[3][128], target[5];
    void *face = index >= 0 && index < 5 && cast_picture_book(presenter) ? cast_original_face(descriptor) : NULL;
    if (face && cast_load(index, cast_chars(face), cast_length(face), paths, target)) {
        void *replacement = cast_replace(descriptor, paths, target);
        if (replacement) {
            lg("MV cast slot=%d body=%s face=%s hair=%s target=%s", index + 1, paths[0], paths[1], paths[2], target[0] ? target : "any");
            descriptor = replacement;
        }
    }
    return cast_original(result, presenter, descriptor, index, method);
}

static void live_cast_init(void)
{
    char mode[12];
    if (!GetEnvironmentVariableA("GKM_MODE", mode, sizeof(mode)) || strcmp(mode, "offline") ||
        !GetEnvironmentVariableW(L"GKM_LIVE_CAST_SELECTION", NULL, 0)) return;
    HMODULE module = GetModuleHandleW(L"GameAssembly.dll");
    if (!module) return;
    static LONG installed;
    if (InterlockedCompareExchange(&installed, 1, 0)) return;
#define CAST_BIND(variable, name) do { \
    *(FARPROC *)&variable = GetProcAddress(module, "il2cpp_" name); \
    if (!variable) { lg("MV cast unavailable: missing IL2CPP export " name); return; } \
} while (0)
    CAST_BIND(cast_domain_get, "domain_get");
    CAST_BIND(cast_get_assemblies, "domain_get_assemblies");
    CAST_BIND(cast_get_image, "assembly_get_image");
    CAST_BIND(cast_find_class, "class_from_name");
    CAST_BIND(cast_get_class, "object_get_class");
    CAST_BIND(cast_get_parent, "class_get_parent");
    CAST_BIND(cast_find_field, "class_get_field_from_name");
    CAST_BIND(cast_read, "field_get_value");
    CAST_BIND(cast_find_method, "class_get_method_from_name");
    CAST_BIND(cast_invoke, "runtime_invoke");
    CAST_BIND(cast_new, "object_new");
    CAST_BIND(cast_string, "string_new");
    CAST_BIND(cast_chars, "string_chars");
    CAST_BIND(cast_length, "string_length");
    CAST_BIND(cast_unbox, "object_unbox");
#undef CAST_BIND
    void *domain = cast_domain_get();
    if (!domain) { InterlockedExchange(&installed, 0); return; }
    size_t count = 0;
    const void **all = cast_get_assemblies(domain, &count);
    for (size_t i = 0; all && i < count; i++) {
        void *presenter = cast_find_class(cast_get_image(all[i]), "Campus.Live", "LivePlayerPresenter");
        if (!presenter) continue;
        const void *const *method = cast_find_method(presenter, "<CreateDescriptors>b__31_0", 2);
        void *target = method ? (void *)*method : NULL;
        MEMORY_BASIC_INFORMATION info;
        if (!target || !VirtualQuery(target, &info, sizeof(info)) || info.AllocationBase != module ||
            !(info.Protect & (PAGE_EXECUTE | PAGE_EXECUTE_READ | PAGE_EXECUTE_READWRITE | PAGE_EXECUTE_WRITECOPY)))
            break;
        /* This hook depends on the hidden tuple return argument. Only install
           for the observed x64 prologue and argument moves. */
        static const uint8_t prologue[] = {0x40,0x55,0x57,0x41,0x54,0x41,0x56,0x48,0x83,0xec,0x38,0x80,0x3d};
        static const uint8_t arguments[] = {0x45,0x8b,0xe1,0x49,0x8b,0xf8,0x48,0x8b,0xea,0x4c,0x8b,0xf1};
        if (memcmp(target, prologue, sizeof(prologue)) || memcmp((uint8_t *)target + 0x12, arguments, sizeof(arguments))) {
            lg("MV cast unavailable: the game build changed");
            return;
        }
        MH_STATUS status = MH_Initialize();
        if ((status == MH_OK || status == MH_ERROR_ALREADY_INITIALIZED) &&
            MH_CreateHook(target, cast_select, (void **)&cast_original) == MH_OK &&
            MH_EnableHook(target) == MH_OK) {
            lg("MV cast ready RVA=%llx", (unsigned long long)((uintptr_t)target - (uintptr_t)module));
            return;
        }
        break;
    }
    lg("MV cast unavailable: stage model method not resolved");
}
