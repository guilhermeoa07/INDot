"""Validação de endereços da Ravencoin (base58check)."""
from __future__ import annotations

import hashlib
from typing import Optional

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

# Versões de rede principais da Ravencoin:
# 60  (0x3c) -> endereços P2PKH (começam com "R")
# 122 (0x7a) -> endereços P2SH  (começam com "r")
_RVN_VERSION_BYTES = (60, 122)


def _b58decode(text: str) -> bytes:
    """Decodifica uma string base58 para bytes."""
    num = 0
    for char in text:
        idx = _B58_ALPHABET.find(char)
        if idx < 0:
            raise ValueError(f"Caractere base58 inválido: {char!r}")
        num = num * 58 + idx

    body = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    leading_zeros = 0
    for char in text:
        if char == "1":
            leading_zeros += 1
        else:
            break
    return b"\x00" * leading_zeros + body


def _double_sha256(data: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def is_valid_rvn_address(address: Optional[str]) -> bool:
    """Retorna True se o endereço for um endereço Ravencoin base58check válido."""
    if not isinstance(address, str):
        return False
    address = address.strip()
    if not address or len(address) > 40:
        return False

    try:
        raw = _b58decode(address)
    except ValueError:
        return False

    if len(raw) != 25:
        return False

    payload, checksum = raw[:-4], raw[-4:]
    if _double_sha256(payload)[:4] != checksum:
        return False

    return payload[0] in _RVN_VERSION_BYTES
