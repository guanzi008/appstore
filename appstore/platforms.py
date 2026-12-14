from __future__ import annotations

from dataclasses import dataclass


class PlatformMappingError(ValueError):
    pass


@dataclass(frozen=True)
class StorePlatform:
    manifest_value: str
    code: int
    pkg_type: int
    system_label: str
    sup_sys: str


@dataclass(frozen=True)
class StoreArch:
    manifest_value: str
    code: str
    label: str


SYSTEM_PLATFORMS = {
    "deepin_23": StorePlatform("Deepin_23", 11, 11, " 社区版V23", "11"),
}

PKG_TYPE_MAP = {
    ("deb", "deb"): 11,
    ("linglong", "layer"): 21,
    ("linglong", "uab"): 22,
}
_PACKAGE_KINDS_BY_TYPE = {str(code): kind for kind, code in PKG_TYPE_MAP.items()}
_PACKAGE_KINDS_BY_FORMAT = {kind[1]: kind for kind in PKG_TYPE_MAP}


def store_package_kind(value: object) -> tuple[str, str] | None:
    text = str(value or "").strip().lower().removesuffix(".0")
    if text == "debian":
        text = "deb"
    return _PACKAGE_KINDS_BY_TYPE.get(text) or _PACKAGE_KINDS_BY_FORMAT.get(text)


ARCHITECTURES = {
    "all": StoreArch("all", "0", "全架构"),
    "amd64": StoreArch("amd64", "4", "X86"),
    "arm64": StoreArch("arm64", "3", "ARM"),
    "loong64": StoreArch("loong64", "6", "loong"),
    "loongarch64": StoreArch("loongarch64", "5", "loongarch64"),
    "mips64": StoreArch("mips64", "1", "mips64"),
    "riscv64": StoreArch("riscv64", "7", "riscv64"),
    "sw64": StoreArch("sw64", "8", "sw64"),
    "sw_64": StoreArch("sw_64", "2", "sw_64"),
}

_ARCH_ALIASES = {
    "x86": "amd64", "x86_64": "amd64", "x86-64": "amd64", "x64": "amd64",
    "aarch64": "arm64", "arm": "arm64", "armv8": "arm64", "loong": "loong64", "mips64el": "mips64",
    "全架构": "all",
}
_ARCH_BY_CODE = {arch.code: arch.manifest_value for arch in ARCHITECTURES.values()}


def normalize_package_arch(value: str) -> str:
    normalized = value.strip().lower()
    return _ARCH_BY_CODE.get(normalized, _ARCH_ALIASES.get(normalized, normalized))


def system_line_scope(package_family: str, code: str) -> str:
    # The store treats the Home/Student and the two V23 lines as overlapping.
    return {"7": "3", "12": "11"}.get(code, code) if package_family == "deb" else code


def resolve_store_platform(value: str) -> StorePlatform:
    normalized = value.strip().lower()
    try:
        return SYSTEM_PLATFORMS[normalized]
    except KeyError as exc:
        raise PlatformMappingError(f"unsupported store platform mapping: {value}") from exc


def resolve_store_arch(value: str) -> StoreArch:
    normalized = normalize_package_arch(value)
    try:
        return ARCHITECTURES[normalized]
    except KeyError as exc:
        raise PlatformMappingError(f"unsupported store architecture mapping: {value}") from exc
