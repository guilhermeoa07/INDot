"""Implementação didática em Python puro do KawPow (ProgPoW 0.9.4 / Ravencoin).

Este módulo implementa:
  * Keccak-f[1600] e Keccak-f[800] (compatíveis com o Keccak original usado em
    criptomoedas, com padding 0x01, e não com o SHA-3/NIST de padding 0x06).
  * Keccak-256 / Keccak-512 no estilo Ethash.
  * Geração do cache leve (light cache) e do L1 cache de 16 KiB por época.
  * Cálculo sob demanda de itens de 2048 bits do DAG a partir do cache leve.
  * Hash KawPow completo (ProgPoW 0.9.4 com as constantes "RAVENCOINK AWPOW").
  * Verificação de alvo (target) e constantes de época.

O caminho "light" evita alocar o DAG completo (~6 GB na época 622): cada item
do DAG é recalculado a partir do cache leve (~100 MB) quando necessário. Isso
é MUITO mais lento que um minerador nativo em CUDA, mas é correto e didático.

Opcionalmente, se o pacote ``pycryptodome`` estiver instalado, ele é usado como
acelerador de Keccak (resultados idênticos). Defina a variável de ambiente
``KAWPOW_PURE_PYTHON=1`` para forçar o Keccak em Python puro.
"""
from __future__ import annotations

import os
import struct
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

MASK32 = 0xFFFFFFFF
MASK64 = 0xFFFFFFFFFFFFFFFF
FNV_PRIME = 0x01000193
FNV_OFFSET_BASIS = 0x811C9DC5

PERIOD_LENGTH = 3
NUM_REGS = 32
NUM_LANES = 16
NUM_CACHE_ACCESSES = 11
NUM_MATH_OPERATIONS = 18
L1_CACHE_SIZE = 16 * 1024
L1_CACHE_NUM_ITEMS = L1_CACHE_SIZE // 4
LIGHT_CACHE_INIT_SIZE = 1 << 24
LIGHT_CACHE_GROWTH = 1 << 17
LIGHT_CACHE_ROUNDS = 3
FULL_DATASET_INIT_SIZE = 1 << 30
FULL_DATASET_GROWTH = 1 << 23
FULL_DATASET_ITEM_PARENTS = 512
KAWPOW_EPOCH_LENGTH = 7500  # blocos por época na Ravencoin

RAVENCOIN_KAWPOW: Tuple[int, ...] = (
    0x00000072,  # R
    0x00000041,  # A
    0x00000056,  # V
    0x00000045,  # E
    0x0000004E,  # N
    0x00000043,  # C
    0x0000004F,  # O
    0x00000049,  # I
    0x0000004E,  # N
    0x0000004B,  # K
    0x00000041,  # A
    0x00000057,  # W
    0x00000050,  # P
    0x0000004F,  # O
    0x00000057,  # W
)

_UNPACK16 = struct.Struct("<16I").unpack_from
_PACK16 = struct.Struct("<16I").pack
_UNPACK64 = struct.Struct("<64I").unpack_from
_UNPACK8 = struct.Struct("<8I").unpack_from
_PACK8 = struct.Struct("<8I").pack


# ---------------------------------------------------------------------------
# Acelerador opcional de Keccak via pycryptodome (mesmo algoritmo Keccak).
# ---------------------------------------------------------------------------
_CRYPTO_KECCAK = None
if os.environ.get("KAWPOW_PURE_PYTHON", "") != "1":
    try:  # pragma: no cover - depende do ambiente
        from Crypto.Hash import keccak as _crypto_keccak  # type: ignore

        _CRYPTO_KECCAK = _crypto_keccak
    except Exception:
        _CRYPTO_KECCAK = None

HAVE_FAST_KECCAK = _CRYPTO_KECCAK is not None


# ---------------------------------------------------------------------------
# Keccak-f[1600] e Keccak original (padding 0x01)
# ---------------------------------------------------------------------------
_KECCAK_RC = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A,
    0x8000000080008000, 0x000000000000808B, 0x0000000080000001,
    0x8000000080008081, 0x8000000000008009, 0x000000000000008A,
    0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
    0x8000000000008003, 0x8000000000008002, 0x8000000000000080,
    0x000000000000800A, 0x800000008000000A, 0x8000000080008081,
    0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)
# Ordem de rotação/permutação do tiny_sha3 (x + 5y).
_KECCAK_ROTC = (
    1, 3, 6, 10, 15, 21, 28, 36, 45, 55, 2, 14,
    27, 41, 56, 8, 25, 43, 62, 18, 39, 61, 20, 44,
)
_KECCAK_PILN = (
    10, 7, 11, 17, 18, 3, 5, 16, 8, 21, 24, 4,
    15, 23, 19, 13, 12, 2, 20, 14, 22, 9, 6, 1,
)


def _rotl64(x: int, s: int) -> int:
    return ((x << s) | (x >> (64 - s))) & MASK64


def keccak_f1600_py(state: List[int]) -> None:
    """Permutação Keccak-f[1600] em Python puro (24 rodadas)."""
    st = state
    rc = _KECCAK_RC
    rotc = _KECCAK_ROTC
    piln = _KECCAK_PILN
    bc = [0] * 5
    mask = MASK64
    for rnd in range(24):
        # Theta
        for i in range(5):
            bc[i] = st[i] ^ st[i + 5] ^ st[i + 10] ^ st[i + 15] ^ st[i + 20]
        for i in range(5):
            t = bc[(i + 4) % 5] ^ (((bc[(i + 1) % 5] << 1) | (bc[(i + 1) % 5] >> 63)) & mask)
            for j in range(0, 25, 5):
                st[j + i] ^= t
        # Rho + Pi
        t = st[1]
        for i in range(24):
            j = piln[i]
            bc[0] = st[j]
            c = rotc[i]
            st[j] = ((t << c) | (t >> (64 - c))) & mask
            t = bc[0]
        # Chi
        for j in range(0, 25, 5):
            b0 = st[j]
            b1 = st[j + 1]
            b2 = st[j + 2]
            b3 = st[j + 3]
            b4 = st[j + 4]
            st[j] = b0 ^ ((~b1) & b2)
            st[j + 1] = b1 ^ ((~b2) & b3)
            st[j + 2] = b2 ^ ((~b3) & b4)
            st[j + 3] = b3 ^ ((~b4) & b0)
            st[j + 4] = b4 ^ ((~b0) & b1)
        # Iota
        st[0] ^= rc[rnd]


def _keccak_py(data: bytes, bits: int) -> bytes:
    """Keccak original (padding 0x01) com saída de 256 ou 512 bits."""
    rate = (1600 - 2 * bits) // 8
    out_len = bits // 8
    st = [0] * 25
    mv = memoryview(data)
    n = len(mv)
    off = 0
    lanes = rate // 8
    while n - off >= rate:
        for i in range(lanes):
            st[i] ^= int.from_bytes(mv[off + 8 * i : off + 8 * i + 8], "little")
        keccak_f1600_py(st)
        off += rate

    # Bloco final: mensagem restante + 0x01 + zeros + 0x80 no último byte.
    rem = bytes(mv[off:])
    pad = bytearray(rate)
    pad[: len(rem)] = rem
    pos = len(rem)
    pad[pos] ^= 0x01
    pad[rate - 1] ^= 0x80
    for i in range(lanes):
        st[i] ^= int.from_bytes(pad[8 * i : 8 * i + 8], "little")
    keccak_f1600_py(st)
    return b"".join(st[i].to_bytes(8, "little") for i in range(out_len // 8))


def keccak256_32_py(data: bytes) -> bytes:
    """Keccak-256 de exatamente 32 bytes (usado na cadeia de seeds)."""
    st = [0] * 25
    st[0] = int.from_bytes(data[0:8], "little")
    st[1] = int.from_bytes(data[8:16], "little")
    st[2] = int.from_bytes(data[16:24], "little")
    st[3] = int.from_bytes(data[24:32], "little")
    st[4] ^= 0x01
    st[16] ^= 0x8000000000000000
    keccak_f1600_py(st)
    return b"".join(st[i].to_bytes(8, "little") for i in range(4))


def keccak512_64_py(data: bytes) -> bytes:
    """Keccak-512 de exatamente 64 bytes (item do cache/DAG)."""
    st = [0] * 25
    for i in range(8):
        st[i] = int.from_bytes(data[8 * i : 8 * i + 8], "little")
    st[8] = 0x8000000000000001  # byte 64 = 0x01, byte 71 = 0x80
    keccak_f1600_py(st)
    return b"".join(st[i].to_bytes(8, "little") for i in range(8))


def keccak256(data: bytes) -> bytes:
    if _CRYPTO_KECCAK is not None:
        h = _CRYPTO_KECCAK.new(digest_bits=256)
        h.update(data)
        return h.digest()
    return _keccak_py(data, 256)


def keccak512(data: bytes) -> bytes:
    if _CRYPTO_KECCAK is not None:
        h = _CRYPTO_KECCAK.new(digest_bits=512)
        h.update(data)
        return h.digest()
    return _keccak_py(data, 512)


def keccak256_32(data: bytes) -> bytes:
    if _CRYPTO_KECCAK is not None:
        h = _CRYPTO_KECCAK.new(digest_bits=256)
        h.update(data)
        return h.digest()
    return keccak256_32_py(data)


def keccak512_64(data: bytes) -> bytes:
    if _CRYPTO_KECCAK is not None:
        h = _CRYPTO_KECCAK.new(digest_bits=512)
        h.update(data)
        return h.digest()
    return keccak512_64_py(data)


# ---------------------------------------------------------------------------
# Keccak-f[800] do ProgPoW (22 rodadas, sem padding)
# ---------------------------------------------------------------------------
_F800_RC = (
    0x00000001, 0x00008082, 0x0000808A, 0x80008000, 0x0000808B, 0x80000001,
    0x80008081, 0x00008009, 0x0000008A, 0x00000088, 0x80008009, 0x8000000A,
    0x8000808B, 0x0000008B, 0x00008089, 0x00008003, 0x00008002, 0x00000080,
    0x0000800A, 0x8000000A, 0x80008081, 0x00008080,
)


def _rol32(x: int, s: int) -> int:
    s &= 31
    if s == 0:
        return x & MASK32
    return ((x << s) | (x >> (32 - s))) & MASK32


def _ror32(x: int, s: int) -> int:
    s &= 31
    if s == 0:
        return x & MASK32
    return ((x >> s) | (x << (32 - s))) & MASK32


def keccak_f800_py(state: List[int]) -> None:
    """Tradução direta de ethash_keccakf800 (cpp-kawpow, Apache-2.0)."""
    rc = _F800_RC
    rol = _rol32
    Aba, Abe, Abi, Abo, Abu = state[0], state[1], state[2], state[3], state[4]
    Aga, Age, Agi, Ago, Agu = state[5], state[6], state[7], state[8], state[9]
    Aka, Ake, Aki, Ako, Aku = state[10], state[11], state[12], state[13], state[14]
    Ama, Ame, Ami, Amo, Amu = state[15], state[16], state[17], state[18], state[19]
    Asa, Ase, Asi, Aso, Asu = state[20], state[21], state[22], state[23], state[24]

    for rnd in range(0, 22, 2):
        # Rodada rnd: A -> E
        Ba = Aba ^ Aga ^ Aka ^ Ama ^ Asa
        Be = Abe ^ Age ^ Ake ^ Ame ^ Ase
        Bi = Abi ^ Agi ^ Aki ^ Ami ^ Asi
        Bo = Abo ^ Ago ^ Ako ^ Amo ^ Aso
        Bu = Abu ^ Agu ^ Aku ^ Amu ^ Asu
        Da = Bu ^ rol(Be, 1)
        De = Ba ^ rol(Bi, 1)
        Di = Be ^ rol(Bo, 1)
        Do = Bi ^ rol(Bu, 1)
        Du = Bo ^ rol(Ba, 1)

        Ba = Aba ^ Da
        Be = rol(Age ^ De, 12)
        Bi = rol(Aki ^ Di, 11)
        Bo = rol(Amo ^ Do, 21)
        Bu = rol(Asu ^ Du, 14)
        Eba = Ba ^ (~Be & Bi) ^ rc[rnd]
        Ebe = Be ^ (~Bi & Bo)
        Ebi = Bi ^ (~Bo & Bu)
        Ebo = Bo ^ (~Bu & Ba)
        Ebu = Bu ^ (~Ba & Be)

        Ba = rol(Abo ^ Do, 28)
        Be = rol(Agu ^ Du, 20)
        Bi = rol(Aka ^ Da, 3)
        Bo = rol(Ame ^ De, 13)
        Bu = rol(Asi ^ Di, 29)
        Ega = Ba ^ (~Be & Bi)
        Ege = Be ^ (~Bi & Bo)
        Egi = Bi ^ (~Bo & Bu)
        Ego = Bo ^ (~Bu & Ba)
        Egu = Bu ^ (~Ba & Be)

        Ba = rol(Abe ^ De, 1)
        Be = rol(Agi ^ Di, 6)
        Bi = rol(Ako ^ Do, 25)
        Bo = rol(Amu ^ Du, 8)
        Bu = rol(Asa ^ Da, 18)
        Eka = Ba ^ (~Be & Bi)
        Eke = Be ^ (~Bi & Bo)
        Eki = Bi ^ (~Bo & Bu)
        Eko = Bo ^ (~Bu & Ba)
        Eku = Bu ^ (~Ba & Be)

        Ba = rol(Abu ^ Du, 27)
        Be = rol(Aga ^ Da, 4)
        Bi = rol(Ake ^ De, 10)
        Bo = rol(Ami ^ Di, 15)
        Bu = rol(Aso ^ Do, 24)
        Ema = Ba ^ (~Be & Bi)
        Eme = Be ^ (~Bi & Bo)
        Emi = Bi ^ (~Bo & Bu)
        Emo = Bo ^ (~Bu & Ba)
        Emu = Bu ^ (~Ba & Be)

        Ba = rol(Abi ^ Di, 30)
        Be = rol(Ago ^ Do, 23)
        Bi = rol(Aku ^ Du, 7)
        Bo = rol(Ama ^ Da, 9)
        Bu = rol(Ase ^ De, 2)
        Esa = Ba ^ (~Be & Bi)
        Ese = Be ^ (~Bi & Bo)
        Esi = Bi ^ (~Bo & Bu)
        Eso = Bo ^ (~Bu & Ba)
        Esu = Bu ^ (~Ba & Be)

        # Rodada rnd + 1: E -> A
        Ba = Eba ^ Ega ^ Eka ^ Ema ^ Esa
        Be = Ebe ^ Ege ^ Eke ^ Eme ^ Ese
        Bi = Ebi ^ Egi ^ Eki ^ Emi ^ Esi
        Bo = Ebo ^ Ego ^ Eko ^ Emo ^ Eso
        Bu = Ebu ^ Egu ^ Eku ^ Emu ^ Esu
        Da = Bu ^ rol(Be, 1)
        De = Ba ^ rol(Bi, 1)
        Di = Be ^ rol(Bo, 1)
        Do = Bi ^ rol(Bu, 1)
        Du = Bo ^ rol(Ba, 1)

        Ba = Eba ^ Da
        Be = rol(Ege ^ De, 12)
        Bi = rol(Eki ^ Di, 11)
        Bo = rol(Emo ^ Do, 21)
        Bu = rol(Esu ^ Du, 14)
        Aba = Ba ^ (~Be & Bi) ^ rc[rnd + 1]
        Abe = Be ^ (~Bi & Bo)
        Abi = Bi ^ (~Bo & Bu)
        Abo = Bo ^ (~Bu & Ba)
        Abu = Bu ^ (~Ba & Be)

        Ba = rol(Ebo ^ Do, 28)
        Be = rol(Egu ^ Du, 20)
        Bi = rol(Eka ^ Da, 3)
        Bo = rol(Eme ^ De, 13)
        Bu = rol(Esi ^ Di, 29)
        Aga = Ba ^ (~Be & Bi)
        Age = Be ^ (~Bi & Bo)
        Agi = Bi ^ (~Bo & Bu)
        Ago = Bo ^ (~Bu & Ba)
        Agu = Bu ^ (~Ba & Be)

        Ba = rol(Ebe ^ De, 1)
        Be = rol(Egi ^ Di, 6)
        Bi = rol(Eko ^ Do, 25)
        Bo = rol(Emu ^ Du, 8)
        Bu = rol(Esa ^ Da, 18)
        Aka = Ba ^ (~Be & Bi)
        Ake = Be ^ (~Bi & Bo)
        Aki = Bi ^ (~Bo & Bu)
        Ako = Bo ^ (~Bu & Ba)
        Aku = Bu ^ (~Ba & Be)

        Ba = rol(Ebu ^ Du, 27)
        Be = rol(Ega ^ Da, 4)
        Bi = rol(Eke ^ De, 10)
        Bo = rol(Emi ^ Di, 15)
        Bu = rol(Eso ^ Do, 24)
        Ama = Ba ^ (~Be & Bi)
        Ame = Be ^ (~Bi & Bo)
        Ami = Bi ^ (~Bo & Bu)
        Amo = Bo ^ (~Bu & Ba)
        Amu = Bu ^ (~Ba & Be)

        Ba = rol(Ebi ^ Di, 30)
        Be = rol(Ego ^ Do, 23)
        Bi = rol(Eku ^ Du, 7)
        Bo = rol(Ema ^ Da, 9)
        Bu = rol(Ese ^ De, 2)
        Asa = Ba ^ (~Be & Bi)
        Ase = Be ^ (~Bi & Bo)
        Asi = Bi ^ (~Bo & Bu)
        Aso = Bo ^ (~Bu & Ba)
        Asu = Bu ^ (~Ba & Be)

    state[0], state[1], state[2], state[3], state[4] = Aba, Abe, Abi, Abo, Abu
    state[5], state[6], state[7], state[8], state[9] = Aga, Age, Agi, Ago, Agu
    state[10], state[11], state[12], state[13], state[14] = Aka, Ake, Aki, Ako, Aku
    state[15], state[16], state[17], state[18], state[19] = Ama, Ame, Ami, Amo, Amu
    state[20], state[21], state[22], state[23], state[24] = Asa, Ase, Asi, Aso, Asu


# ---------------------------------------------------------------------------
# Utilidades ProgPoW
# ---------------------------------------------------------------------------
def fnv1a(u: int, v: int) -> int:
    return ((u ^ v) * FNV_PRIME) & MASK32


def fnv1(u: int, v: int) -> int:
    return ((u * FNV_PRIME) & MASK32) ^ (v & MASK32)


def _mul_hi32(a: int, b: int) -> int:
    return ((a * b) >> 32) & MASK32


def _clz32(x: int) -> int:
    return 32 - x.bit_length() if x else 32


def _popcount32(x: int) -> int:
    return bin(x).count("1")


def _kiss_next(rng: List[int]) -> int:
    z, w, jsr, jcong = rng
    z = (36969 * (z & 0xFFFF) + (z >> 16)) & MASK32
    w = (18000 * (w & 0xFFFF) + (w >> 16)) & MASK32
    jcong = (69069 * jcong + 1234567) & MASK32
    jsr ^= (jsr << 17) & MASK32
    jsr ^= jsr >> 13
    jsr ^= (jsr << 5) & MASK32
    jsr &= MASK32
    rng[0], rng[1], rng[2], rng[3] = z, w, jsr, jcong
    return (((((z << 16) + w) & MASK32) ^ jcong) + jsr) & MASK32


def _random_math(a: int, b: int, selector: int) -> int:
    sel = selector % 11
    if sel == 0:
        return (a + b) & MASK32
    if sel == 1:
        return (a * b) & MASK32
    if sel == 2:
        return _mul_hi32(a, b)
    if sel == 3:
        return a if a < b else b
    if sel == 4:
        return _rol32(a, b)
    if sel == 5:
        return _ror32(a, b)
    if sel == 6:
        return a & b
    if sel == 7:
        return a | b
    if sel == 8:
        return a ^ b
    if sel == 9:
        return _clz32(a) + _clz32(b)
    return _popcount32(a) + _popcount32(b)


def _random_merge(a: int, b: int, selector: int) -> int:
    x = ((selector >> 16) % 31) + 1
    sel = selector & 3
    if sel == 0:
        return (a * 33 + b) & MASK32
    if sel == 1:
        return ((a ^ b) * 33) & MASK32
    if sel == 2:
        return _rol32(a, x) ^ b
    return _ror32(a, x) ^ b


# ---------------------------------------------------------------------------
# Época, cache leve e DAG
# ---------------------------------------------------------------------------
def epoch_from_block(block_number: int) -> int:
    return int(block_number) // KAWPOW_EPOCH_LENGTH


def calculate_epoch_seed(epoch_number: int) -> bytes:
    seed = b"\x00" * 32
    for _ in range(int(epoch_number)):
        seed = keccak256_32(seed)
    return seed


def _is_odd_prime(number: int) -> bool:
    d = 3
    while d * d <= number:
        if number % d == 0:
            return False
        d += 2
    return True


def find_largest_prime(upper_bound: int) -> int:
    n = int(upper_bound)
    if n < 2:
        return 0
    if n == 2:
        return 2
    if n % 2 == 0:
        n -= 1
    while not _is_odd_prime(n):
        n -= 2
    return n


def calculate_light_cache_num_items(epoch_number: int) -> int:
    upper = (LIGHT_CACHE_INIT_SIZE // 64) + int(epoch_number) * (LIGHT_CACHE_GROWTH // 64)
    return find_largest_prime(upper)


def calculate_full_dataset_num_items(epoch_number: int) -> int:
    upper = (FULL_DATASET_INIT_SIZE // 128) + int(epoch_number) * (
        FULL_DATASET_GROWTH // 128
    )
    return find_largest_prime(upper)


class EpochContext:
    """Contexto de uma época: cache leve + L1 cache (16 KiB)."""

    def __init__(
        self,
        epoch: int,
        cache: Any,
        cache_num_items: int,
        full_num_items: int,
        l1_words: Sequence[int],
    ) -> None:
        self.epoch = int(epoch)
        self.cache = cache  # bytes, bytearray ou memoryview de 64 * cache_num_items
        self.cache_num_items = int(cache_num_items)
        self.full_num_items = int(full_num_items)
        self.l1_words = l1_words
        self.seed_hash = calculate_epoch_seed(self.epoch)


def _xor64(a: bytes, b: bytes) -> bytes:
    return (int.from_bytes(a, "little") ^ int.from_bytes(b, "little")).to_bytes(64, "little")


def build_light_cache(
    epoch_number: int,
    progress: Optional[Callable[[str, int, int], None]] = None,
) -> bytearray:
    """Constrói o cache leve da época (64 bytes por item) em Python."""
    n = calculate_light_cache_num_items(epoch_number)
    cache = bytearray(64 * n)
    seed = calculate_epoch_seed(epoch_number)

    item = keccak512(seed)
    cache[0:64] = item
    report = max(1, n // 100)
    for i in range(1, n):
        item = keccak512_64(item)
        off = i * 64
        cache[off : off + 64] = item
        if progress is not None and i % report == 0:
            progress("cache_init", i, n)

    for rnd in range(LIGHT_CACHE_ROUNDS):
        for i in range(n):
            off = i * 64
            # Primeiros 4 bytes do item como uint32 little-endian.
            t = int.from_bytes(cache[off : off + 4], "little")
            v = t % n
            w = (n + i - 1) % n
            x = _xor64(cache[v * 64 : v * 64 + 64], cache[w * 64 : w * 64 + 64])
            cache[off : off + 64] = keccak512_64(x)
            if progress is not None and i % report == 0:
                progress("cache_round_%d" % (rnd + 1), i, n)

    if progress is not None:
        progress("cache_done", n, n)
    return cache


def calculate_dataset_item_2048(context: EpochContext, index: int) -> bytes:
    """Calcula um item de 2048 bits do DAG (4 hashes de 512 bits)."""
    cache = context.cache
    n = context.cache_num_items
    seeds: List[int] = []
    mixes: List[List[int]] = []
    base = int(index) * 4
    for k in range(4):
        item_index = base + k
        seed = item_index & MASK32
        w = list(_UNPACK16(cache, (item_index % n) * 64))
        w[0] ^= seed
        mix = list(_UNPACK16(keccak512(_PACK16(*w)), 0))
        seeds.append(seed)
        mixes.append(mix)

    fnv_prime = FNV_PRIME
    mask = MASK32
    for j in range(FULL_DATASET_ITEM_PARENTS):
        for k in range(4):
            mix = mixes[k]
            t = fnv1(seeds[k] ^ j, mix[j & 15])
            cw = _UNPACK16(cache, (t % n) * 64)
            for q in range(16):
                mix[q] = ((mix[q] * fnv_prime) & mask) ^ cw[q]

    out = bytearray(256)
    for k in range(4):
        out[k * 64 : (k + 1) * 64] = keccak512(_PACK16(*mixes[k]))
    return bytes(out)


def build_l1_cache(
    context: EpochContext,
    progress: Optional[Callable[[str, int, int], None]] = None,
) -> List[int]:
    """Preenche o L1 cache (primeiros 512 itens de 2048 bits do DAG)."""
    l1: List[int] = []
    total = L1_CACHE_NUM_ITEMS // 64  # 64 palavras uint32 por item de 2048 bits
    for i in range(total):
        item = calculate_dataset_item_2048(context, i)
        l1.extend(_UNPACK64(item, 0))
        if progress is not None and (i % 8 == 0 or i == total - 1):
            progress("l1_cache", i + 1, total)
    return l1


def _cache_file_paths(cache_dir: str, epoch: int) -> Tuple[Path, Path]:
    d = Path(cache_dir)
    return (
        d / ("kawpow_epoch_%d_light_cache_v1.bin" % epoch),
        d / ("kawpow_epoch_%d_l1_cache_v1.bin" % epoch),
    )


def build_epoch_context(
    epoch_number: int,
    progress: Optional[Callable[[str, int, int], None]] = None,
    cache_dir: Optional[str] = None,
    use_disk_cache: bool = True,
) -> EpochContext:
    """Constrói (ou carrega do disco) o contexto completo de uma época."""
    epoch = int(epoch_number)
    n = calculate_light_cache_num_items(epoch)
    full_n = calculate_full_dataset_num_items(epoch)
    cache: Any = None

    cache_path: Optional[Path] = None
    l1_path: Optional[Path] = None
    if cache_dir and use_disk_cache:
        cache_path, l1_path = _cache_file_paths(cache_dir, epoch)
        try:
            if cache_path.is_file() and cache_path.stat().st_size == 64 * n:
                with cache_path.open("rb") as fh:
                    cache = bytearray(fh.read())
                if progress is not None:
                    progress("cache_loaded", n, n)
        except Exception:
            cache = None

    if cache is None:
        cache = build_light_cache(epoch, progress=progress)
        if cache_path is not None:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache_path.with_name(cache_path.name + ".tmp")
                with tmp.open("wb") as fh:
                    fh.write(cache)
                os.replace(str(tmp), str(cache_path))
                if progress is not None:
                    progress("cache_saved", n, n)
            except Exception:
                if progress is not None:
                    progress("cache_save_failed", n, n)

    context = EpochContext(epoch, cache, n, full_n, [])
    l1: Optional[List[int]] = None
    if l1_path is not None:
        try:
            if l1_path.is_file() and l1_path.stat().st_size == L1_CACHE_SIZE:
                with l1_path.open("rb") as fh:
                    l1 = list(struct.unpack("<%dI" % L1_CACHE_NUM_ITEMS, fh.read()))
                if progress is not None:
                    progress("l1_loaded", 1, 1)
        except Exception:
            l1 = None

    if l1 is None:
        l1 = build_l1_cache(context, progress=progress)
        if l1_path is not None:
            try:
                l1_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = l1_path.with_name(l1_path.name + ".tmp")
                with tmp.open("wb") as fh:
                    fh.write(struct.pack("<%dI" % L1_CACHE_NUM_ITEMS, *l1))
                os.replace(str(tmp), str(l1_path))
            except Exception:
                pass
    context.l1_words = l1
    return context


# ---------------------------------------------------------------------------
# Hash KawPow
# ---------------------------------------------------------------------------
def _mix_rng_base(state_words: Sequence[int]) -> Tuple[List[int], Tuple[int, ...], Tuple[int, ...]]:
    seed_lo = int(state_words[0]) & MASK32
    seed_hi = int(state_words[1]) & MASK32
    z = fnv1a(FNV_OFFSET_BASIS, seed_lo)
    w = fnv1a(z, seed_hi)
    jsr = fnv1a(w, seed_lo)
    jcong = fnv1a(jsr, seed_hi)
    rng = [z, w, jsr, jcong]
    dst_seq = list(range(NUM_REGS))
    src_seq = list(range(NUM_REGS))
    for i in range(NUM_REGS, 1, -1):
        j = _kiss_next(rng) % i
        dst_seq[i - 1], dst_seq[j] = dst_seq[j], dst_seq[i - 1]
        j = _kiss_next(rng) % i
        src_seq[i - 1], src_seq[j] = src_seq[j], src_seq[i - 1]
    return rng, tuple(dst_seq), tuple(src_seq)


def _init_mix(hash_seed: Sequence[int]) -> List[List[int]]:
    seed_lo = int(hash_seed[0]) & MASK32
    seed_hi = int(hash_seed[1]) & MASK32
    z = fnv1a(FNV_OFFSET_BASIS, seed_lo)
    w = fnv1a(z, seed_hi)
    mix: List[List[int]] = []
    for lane in range(NUM_LANES):
        jsr = fnv1a(w, lane)
        jcong = fnv1a(jsr, lane)
        rng = [z, w, jsr, jcong]
        mix.append([_kiss_next(rng) for _ in range(NUM_REGS)])
    return mix


def _progpow_round(
    context: EpochContext,
    r: int,
    mix: List[List[int]],
    base_rng: Sequence[int],
    dst_seq: Sequence[int],
    src_seq: Sequence[int],
) -> None:
    l1 = context.l1_words
    full_half = context.full_num_items // 2
    item_index = mix[r % NUM_LANES][0] % full_half
    item_words = _UNPACK64(calculate_dataset_item_2048(context, item_index), 0)

    rng = list(base_rng)
    dst_counter = 0
    src_counter = 0
    random_merge = _random_merge
    random_math = _random_math
    kiss_next = _kiss_next

    max_operations = NUM_MATH_OPERATIONS if NUM_MATH_OPERATIONS > NUM_CACHE_ACCESSES else NUM_CACHE_ACCESSES
    for i in range(max_operations):
        if i < NUM_CACHE_ACCESSES:
            src = src_seq[src_counter % NUM_REGS]
            src_counter += 1
            dst = dst_seq[dst_counter % NUM_REGS]
            dst_counter += 1
            sel = kiss_next(rng)
            for lane in range(NUM_LANES):
                ml = mix[lane]
                offset = ml[src] % L1_CACHE_NUM_ITEMS
                ml[dst] = random_merge(ml[dst], l1[offset], sel)
        if i < NUM_MATH_OPERATIONS:
            src_rnd = kiss_next(rng) % (NUM_REGS * (NUM_REGS - 1))
            src1 = src_rnd % NUM_REGS
            src2 = src_rnd // NUM_REGS
            if src2 >= src1:
                src2 += 1
            sel1 = kiss_next(rng)
            dst = dst_seq[dst_counter % NUM_REGS]
            dst_counter += 1
            sel2 = kiss_next(rng)
            for lane in range(NUM_LANES):
                ml = mix[lane]
                data = random_math(ml[src1], ml[src2], sel1)
                ml[dst] = random_merge(ml[dst], data, sel2)

    num_words_per_lane = 4
    dsts = [0, 0, 0, 0]
    for i in range(1, num_words_per_lane):
        dsts[i] = dst_seq[dst_counter % NUM_REGS]
        dst_counter += 1
    sels = [kiss_next(rng) for _ in range(num_words_per_lane)]

    for lane in range(NUM_LANES):
        ml = mix[lane]
        offset = ((lane ^ r) % NUM_LANES) * num_words_per_lane
        for i in range(num_words_per_lane):
            ml[dsts[i]] = random_merge(ml[dsts[i]], item_words[offset + i], sels[i])


def hash_mix(context: EpochContext, block_number: int, hash_seed: Sequence[int]) -> bytes:
    mix = _init_mix(hash_seed)
    number = int(block_number) // PERIOD_LENGTH
    new_state = [number & MASK32, (number >> 32) & MASK32]
    base_rng, dst_seq, src_seq = _mix_rng_base(new_state)

    for r in range(64):
        # O estado do RNG é copiado a cada rodada (semântica do C++).
        _progpow_round(context, r, mix, base_rng, dst_seq, src_seq)

    lane_hash: List[int] = []
    for lane in range(NUM_LANES):
        h = FNV_OFFSET_BASIS
        ml = mix[lane]
        for i in range(NUM_REGS):
            h = fnv1a(h, ml[i])
        lane_hash.append(h)

    mix_words = [FNV_OFFSET_BASIS] * 8
    for lane in range(NUM_LANES):
        idx = lane % 8
        mix_words[idx] = fnv1a(mix_words[idx], lane_hash[lane])
    return _PACK8(*mix_words)


def kawpow_hash(
    context: EpochContext,
    header_hash: bytes,
    nonce: int,
    block_number: int,
) -> Tuple[bytes, bytes]:
    """Calcula KawPow. Retorna (final_hash_bytes, mix_hash_bytes)."""
    if len(header_hash) != 32:
        raise ValueError("header_hash deve ter 32 bytes")
    header_words = _UNPACK8(header_hash, 0)

    state = [0] * 25
    for i in range(8):
        state[i] = header_words[i]
    state[8] = int(nonce) & MASK32
    state[9] = (int(nonce) >> 32) & MASK32
    for i in range(15):
        state[10 + i] = RAVENCOIN_KAWPOW[i]
    keccak_f800_py(state)
    state2 = state[:8]
    hash_seed = [state2[0], state2[1]]
    mix_bytes = hash_mix(context, block_number, hash_seed)

    final_state = [0] * 25
    for i in range(8):
        final_state[i] = state2[i]
    mix_words = _UNPACK8(mix_bytes, 0)
    for i in range(8):
        final_state[8 + i] = mix_words[i]
    for i in range(9):
        final_state[16 + i] = RAVENCOIN_KAWPOW[i]
    keccak_f800_py(final_state)

    final_bytes = _PACK8(*final_state[:8])
    return final_bytes, mix_bytes


def meets_target(final_hash: bytes, target: int) -> bool:
    """Compara o hash final (big-endian) com o alvo de share da pool."""
    return int.from_bytes(final_hash, "big") <= int(target)


def seed_hash_for_epoch(epoch_number: int) -> bytes:
    return calculate_epoch_seed(epoch_number)


# ---------------------------------------------------------------------------
# Vetores de teste oficiais (cpp-kawpow / ProgPoW 0.9.4 Ravencoin)
# ---------------------------------------------------------------------------
TEST_VECTORS = (
    {
        "block": 0,
        "header": "00" * 32,
        "nonce": "0000000000000000",
        "mix": "6e97b47b134fda0c7888802988e1a373affeb28bcd813b6e9a0fc669c935d03a",
        "final": "e601a7257a70dc48fccc97a7330d704d776047623b92883d77111fb36870f3d1",
    },
    {
        "block": 49,
        "header": "63155f732f2bf556967f906155b510c917e48e99685ead76ea83f4eca03ab12b",
        "nonce": "0000000007073c07",
        "mix": "d36f7e815ee09e74eceb9c96993a3d681edf2bf0921fc7bb710364042db99777",
        "final": "e7ced124598fd2500a55ad9f9f48e3569327fe50493c77a4ac9799b96efb9463",
    },
    {
        "block": 50,
        "header": "9e7248f20914913a73d80a70174c331b1d34f260535ac3631d770e656b5dd922",
        "nonce": "00000000076e482e",
        "mix": "d6dc634ae837e2785b347648ea515e25e5d8821ae0b95e1c2a9c2d497e0dcfbd",
        "final": "ab0ad7ef8d8ee317dd12d10310aceed7321d34fb263791c2de5776a6658d177e",
    },
    {
        "block": 99,
        "header": "de37e1824c86d35d154cf65a88de6d9286aec4f7f10c3fc9f0fa1bcc2687188d",
        "nonce": "000000003917afab",
        "mix": "fa706860e5e0e830d5d1d7157e5bea7f5f8a350c7c8612ac1d1fcf2974d64244",
        "final": "aa85340690f2e907054324a5021937910e15edfd1ef1577231843e7d32ec3a61",
    },
    {
        "block": 29950,
        "header": "ac7b55e801511b77e11d52e9599206101550144525b5679f2dab19386f23dcce",
        "nonce": "005d409dbc23a62a",
        "mix": "5359807b77a74878269c3a3044df8618a576ce8dc52e1c48d927d4a60e7c6b79",
        "final": "022019e5408683f7f8326b4e46b42864a3a069f17b6151e434fcaedecaadd918",
    },
    {
        "block": 30000,
        "header": "d34519f72c97cae8892c277776259db3320820cb5279a299d0ef1e155e5c6454",
        "nonce": "005db8607994ff30",
        "mix": "de0348b69bf91dfe2c3d3dba6f0132e9048a5284e57b8d9d20adc5f3dc0d3236",
        "final": "c7953d848cda6e304f77b4c6d735645c8e8508a5e74c9e9814ef37b19087cd6c",
    },
    {
        "block": 170915,
        "header": "5b3e8dfa1aafd3924a51f33e2d672d8dae32fa528d8b1d378d6e4db0ec5d665d",
        "nonce": "0000000044975727",
        "mix": "efb29147484c434f1cc59629da90fd0343e3b047407ecd36e9ad973bd51bbac5",
        "final": "e7e6bb3b2f9acd3864bc86f72f87237eaf475633ef650c726ac80eb0adf116b6",
    },
)

# L1 cache da época 0 (primeiras 20 palavras uint32), cpp-kawpow test_progpow.cpp.
TEST_L1_EPOCH0 = (
    2492749011, 430724829, 2029256771, 3095580433, 3583790154, 3025086503,
    805985885, 4121693337, 2320382801, 3763444918, 1006127899, 1480743010,
    2592936015, 2598973744, 3038068233, 2754267228, 2867798800, 2342573634,
    467767296, 246004123,
)

# Hash Keccak-256 do cache leve da época 0 (cpp-kawpow test_ethash.cpp).
TEST_CACHE_HASH_EPOCH0 = "35ded12eecf2ce2e8da2e15c06d463aae9b84cb2530a00b932e4bbc484cde353"

# Item 2048 bits (índice 0) sobre cache falso (preenchimento constante).
TEST_FAKE_CACHE_FILL_WORD = 0xE14A54A1B2C3D4E5
TEST_FAKE_ITEM2048_0 = (
    "249b779178ab36972cf2c8510bb121124570bd1558da801773ba575c3a5c82f4"
    "86770788b2e6093040b1e9f582bea6f7033368ff3633359f7d9aad20cc57e08c"
    "2c482904daa8167586456a2e97e2308c8d74d9f5fc531536dfbe0afc48f9ab86"
    "5b8d3d990cb071e1b16f211aacd740ec2404ce1333936a19eeb3e62aeed08fc8"
    "7545c0be918e21dc7cf36443e4197af7b5707bb6149745a1131de8e13287498a"
    "5c04846978cdae7e02ddaa8c389ef50bd3687d3b4cfb577c66e73febb0ff0820"
    "25ac24c17584eaf9ea498fe4bbf6513ddfaca06e57508b59c68e0e8acefadf33"
    "6a50b70cd63b8ba1f200ac04c5f3185b73193e7db76321bdb8af28b7fbb2ab45"
)
