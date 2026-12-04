#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="$ROOT_DIR/src/module/bin"
WORK_DIR="${RUNNER_TEMP:-/tmp}/ancli-proot-build"

PROOT_URL="https://github.com/proot-me/proot/archive/refs/tags/v5.5.0.tar.gz"
PROOT_SHA256="287cfb27f58e100b0153006cb352268225bb9ad9d41d9b52ed56d01a22c13e6f"

NDK_DIR="${ANDROID_NDK_HOME:-${ANDROID_NDK_LATEST_HOME:-${ANDROID_NDK_ROOT:-}}}"
if [ -z "$NDK_DIR" ] && [ -d "/usr/local/lib/android/sdk/ndk" ]; then
    NDK_DIR="$(find /usr/local/lib/android/sdk/ndk -maxdepth 1 -mindepth 1 -type d | sort -V | tail -n 1)"
fi
[ -n "$NDK_DIR" ] && [ -d "$NDK_DIR/toolchains/llvm/prebuilt/linux-x86_64/bin" ] || {
    echo "[X] Android NDK toolchain not found" >&2
    exit 1
}
TOOLCHAIN="$NDK_DIR/toolchains/llvm/prebuilt/linux-x86_64/bin"

rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR" "$OUT_DIR/arm64" "$OUT_DIR/x86_64"

curl -fsSL "$PROOT_URL" -o "$WORK_DIR/proot.tar.gz"
echo "$PROOT_SHA256  $WORK_DIR/proot.tar.gz" | sha256sum --check --status
tar -xzf "$WORK_DIR/proot.tar.gz" -C "$WORK_DIR"
PROOT_SRC="$WORK_DIR/proot-5.5.0"

# Map Linux syscall 439 (faccessat2) on ARM64/ARM: proot v5.5.0 implements
# PR_clone3 (435) and PR_fchmodat2 (452), and enter.c/seccomp.c/x86_64/x32
# already support PR_faccessat2, but sysnums-arm64.h and sysnums-arm.h still
# omit [ 439 ] = PR_faccessat2. Without this mapping, Go (exec.LookPath) /
# glibc faccessat2(AT_EACCESS) runs untranslated against host Android root
# and fails with ENOENT for /usr/local/bin/bash.
for _sysnums in "$PROOT_SRC/src/syscall/sysnums-arm64.h" "$PROOT_SRC/src/syscall/sysnums-arm.h"; do
    if ! grep -q 'PR_faccessat2' "$_sysnums"; then
        awk '/^\};$/ { print "\t[ 439 ] = PR_faccessat2," } { print }' "$_sysnums" > "$_sysnums.tmp"
        mv -f "$_sysnums.tmp" "$_sysnums"
    fi
    grep -Eq '\[[[:space:]]*439[[:space:]]*\][[:space:]]*=[[:space:]]*PR_faccessat2' "$_sysnums" || {
        echo "[X] Failed to patch PR_faccessat2 into $_sysnums" >&2
        exit 1
    }
    grep -Eq '\[[[:space:]]*435[[:space:]]*\][[:space:]]*=[[:space:]]*PR_clone3' "$_sysnums" || {
        echo "[X] Expected PR_clone3 in $_sysnums" >&2
        exit 1
    }
done

# Fetch talloc 2.4.2 from upstream samba-team/samba GitHub tag (commit-pinned).
TALLOC_COMMIT="f28966c1638806a5af1fa4e451b668af638491ce"
git clone --depth 1 --branch talloc-2.4.2 --filter=blob:none --sparse \
    https://github.com/samba-team/samba.git "$WORK_DIR/samba"
git -C "$WORK_DIR/samba" sparse-checkout set lib/talloc lib/replace
[ "$(git -C "$WORK_DIR/samba" rev-parse HEAD)" = "$TALLOC_COMMIT" ] || {
    echo "[X] talloc commit mismatch" >&2
    exit 1
}
TALLOC_SRC="$WORK_DIR/samba/lib/talloc"
REPLACE_SRC="$WORK_DIR/samba/lib/replace"

build_arch() {
    local arch="$1"
    local triple="$2"
    local cc="$TOOLCHAIN/${triple}24-clang"
    local ar="$TOOLCHAIN/llvm-ar"
    local strip_bin="$TOOLCHAIN/llvm-strip"
    local stage="$WORK_DIR/build-$arch"
    mkdir -p "$stage/talloc" "$stage/proot"
    cp -a "$PROOT_SRC/src/." "$stage/proot/"
    [ -d "$PROOT_SRC/lib" ] && cp -a "$PROOT_SRC/lib" "$stage/lib"
    sed -i 's/#define HAS_LOADER_32BIT true/\/* #undef HAS_LOADER_32BIT *\//g' "$stage/proot/arch.h"

    cat > "$stage/talloc/config.h" <<'EOF'
#define __STDC_WANT_LIB_EXT1__ 1
#include <stdio.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <errno.h>
#include <unistd.h>
#include <sys/types.h>
#include <dlfcn.h>
/* NDK sys/types.h already defines useconds_t; prevent replace.h's fallback typedef. */
#define useconds_t __ancli_replace_useconds_t
#define TALLOC_BUILD_VERSION_MAJOR 2
#define TALLOC_BUILD_VERSION_MINOR 4
#define TALLOC_BUILD_VERSION_RELEASE 2
#define HAVE_CONSTRUCTOR_ATTRIBUTE 1
#define HAVE_VA_COPY 1
#define HAVE_STRNLEN 1
#define HAVE_BOOL 1
#define HAVE_INTPTR_T 1
#define HAVE_UINTPTR_T 1
#define HAVE_PTRDIFF_T 1
#define HAVE_USECONDS_T 1
#define HAVE_STDBOOL_H 1
#define HAVE_STDINT_H 1
#define HAVE_STDDEF_H 1
#define HAVE_STDARG_H 1
#define HAVE_STDIO_H 1
#define HAVE_STDLIB_H 1
#define HAVE_STRING_H 1
#define HAVE_LIMITS_H 1
#define HAVE_ERRNO_H 1
#define HAVE_UNISTD_H 1
#define HAVE_SYS_TYPES_H 1
#define HAVE_DLFCN_H 1
#define HAVE_STRLCPY 1
#define HAVE_STRLCAT 1
#define HAVE_MEMMOVE 1
#define HAVE_MEMMEM 1
#define HAVE_PRINTF 1
#define HAVE_FPRINTF 1
#define HAVE_SNPRINTF 1
#define HAVE_VSNPRINTF 1
#define HAVE_C99_VSNPRINTF 1
#define HAVE_ASPRINTF 1
#define HAVE_VASPRINTF 1
#define HAVE_STRDUP 1
#define HAVE_STRNDUP 1
EOF
    "$cc" -O2 -D__STDC_WANT_LIB_EXT1__=1 -I"$TALLOC_SRC" -I"$REPLACE_SRC" -I"$stage/talloc" -include "$stage/talloc/config.h" \
        -c "$TALLOC_SRC/talloc.c" -o "$stage/talloc/talloc.o"

    cat > "$stage/talloc/tls_align.c" <<'EOF'
#ifdef __ANDROID__
/* Android Bionic static TLS init requires PT_TLS alignment >= 64 on ARM64
 * (and >= 32 on ARM). Static NDK libc.a only aligns .tdata to 8 bytes, and
 * android24-clang defaults to -femulated-tls, so without -fno-emulated-tls
 * ld.lld emits PT_TLS p_align = 8 and Bionic aborts at runtime with
 * "executable's TLS segment is underaligned". */
__attribute__((aligned(64), used))
__thread unsigned char ancli_bionic_tls_align_guard[64] = { 1 };

const void *ancli_bionic_tls_keep(void) {
    return (const void *)ancli_bionic_tls_align_guard;
}
#endif
EOF
    "$cc" -O2 -fno-emulated-tls -ftls-model=local-exec -c "$stage/talloc/tls_align.c" -o "$stage/talloc/tls_align.o"
    "$ar" rcs "$stage/talloc/libtalloc.a" "$stage/talloc/talloc.o" "$stage/talloc/tls_align.o"

    cat > "$stage/talloc/pkg-config" <<'EOF'
#!/bin/sh
exit 0
EOF
    chmod 755 "$stage/talloc/pkg-config"

    make -C "$stage/proot" -j"$(nproc)" \
        V=1 \
        CC="$cc" \
        LD="$cc" \
        LD_CMD="$TOOLCHAIN/ld.lld" \
        STRIP="$strip_bin" \
        OBJCOPY="$TOOLCHAIN/llvm-objcopy" \
        OBJDUMP="$TOOLCHAIN/llvm-objdump" \
        PKG_CONFIG="$stage/talloc/pkg-config" \
        WITHOUT_PYTHON=1 \
        HAS_SWIG="" \
        HAS_PYTHON_CONFIG="" \
        CHECK_PYTHON_EXTENSION="" \
        PYTHON_CONFIG=/bin/false \
        SWIG=/bin/false \
        CFLAGS="-O2 -I$TALLOC_SRC -I$stage/proot -D_FILE_OFFSET_BITS=64 -D_GNU_SOURCE -Wno-error" \
        LDFLAGS="-Wl,-u,ancli_bionic_tls_keep $stage/talloc/tls_align.o -L$stage/talloc -ltalloc -static" \
        proot

    "$strip_bin" "$stage/proot/proot" || true
    python3 - "$stage/proot/proot" "$arch" <<'PY'
import struct, sys

path, arch = sys.argv[1], sys.argv[2]
data = open(path, "rb").read()
assert data[:4] == b"\x7fELF" and data[4] == 2, f"{path}: expected 64-bit ELF"
e_phoff = struct.unpack_from("<Q", data, 32)[0]
e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
tls_headers = []
for i in range(e_phnum):
    off = e_phoff + i * e_phentsize
    p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align = struct.unpack_from("<IIQQQQQQ", data, off)
    if p_type == 7:  # PT_TLS
        tls_headers.append((p_vaddr, p_offset, p_filesz, p_memsz, p_align))
for p_vaddr, p_offset, p_filesz, p_memsz, p_align in tls_headers:
    assert p_align >= 64, f"{arch} {path}: PT_TLS align={p_align} < 64 (Bionic abort)"
    assert p_vaddr % p_align == 0, f"{arch} {path}: PT_TLS skew vaddr={hex(p_vaddr)} align={p_align}"
    print(f"[OK] {arch} PT_TLS: vaddr={hex(p_vaddr)} filesz={p_filesz} memsz={p_memsz} align={p_align}")
if not tls_headers:
    print(f"[OK] {arch}: no PT_TLS segment")
PY
    cp -f "$stage/proot/proot" "$OUT_DIR/$arch/proot"
    chmod 755 "$OUT_DIR/$arch/proot"
    if [ "$arch" = "x86_64" ]; then
        for ldr in loader/loader loader/loader-m32; do
            if [ -f "$stage/proot/$ldr" ]; then
                cp -f "$stage/proot/$ldr" "$OUT_DIR/x86_64/$(basename "$ldr")"
                chmod 755 "$OUT_DIR/x86_64/$(basename "$ldr")"
            fi
        done
    fi
}

build_arch arm64 aarch64-linux-android
build_arch x86_64 x86_64-linux-android
cp -f "$OUT_DIR/arm64/proot" "$OUT_DIR/proot"
chmod 755 "$OUT_DIR/proot"
ls -lh "$OUT_DIR/proot" "$OUT_DIR/arm64/proot" "$OUT_DIR/x86_64/proot"
