from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path

from appstore.appstore_client import AppStoreClient
from appstore.capabilities import CapabilityCache, system_lines_for_arch
from appstore.models import AppRecord, PackageInfo, PackageRecord, ReleaseRecord, TargetRecord, UploadedFileRef
from appstore.platforms import (
    PKG_TYPE_MAP,
    PlatformMappingError,
    normalize_package_arch,
    resolve_store_arch,
    store_package_kind,
    system_line_scope,
)
from appstore.update_payload import (
    DRAFT_STATUS,
    baseline_ids_from_value,
    baseline_id_objects,
    baseline_system_id_objects,
    build_reused_basic_info,
    build_reused_fit_info,
    build_reused_lan_infos,
    draft_detail_id,
    extract_detail_data,
    merge_origin_pkgs,
    normalize_website_for_submit,
    normalize_origin_pkg,
    origin_pkg_id,
)


class ValidationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ValidatedPackage:
    package: PackageRecord
    package_info: PackageInfo
    targets: tuple[TargetRecord, ...]


@dataclass(frozen=True)
class ValidatedRelease:
    app: AppRecord
    release: ReleaseRecord
    package_family: str
    packages: tuple[ValidatedPackage, ...]
    system_line_labels: dict[str, str]


def _target_display_label(target: TargetRecord) -> str:
    baseline_ids = _target_baseline_ids(target)
    if baseline_ids:
        return f"{target.sup_sys_code}:{','.join(baseline_ids)}"
    if target.baseline_id:
        return f"{target.sup_sys_code}:{target.baseline_id}"
    return target.sup_sys_code


def _target_baseline_ids(target: TargetRecord) -> tuple[str, ...]:
    normalized: list[str] = []
    explicit = tuple(str(value).strip() for value in getattr(target, "baseline_ids", ()) if str(value).strip())
    if explicit:
        for baseline_id in explicit:
            if baseline_id not in normalized:
                normalized.append(baseline_id)
        return tuple(normalized)
    if target.baseline_id:
        return (target.baseline_id,)
    return ()


def _resolve_region_codes(region: str) -> list[int]:
    normalized = [token.strip() for token in str(region or "1").split(",")]
    result: list[int] = []
    for token in normalized:
        if not token:
            continue
        try:
            value = int(token)
        except ValueError:
            continue
        if value not in result:
            result.append(value)
    return result or [1]


def _adapt_code_objects(codes: tuple[str, ...] | list[str] | None) -> list[dict]:
    if codes is None:
        return []
    result: list[dict] = []
    seen: set[str] = set()
    for code in codes:
        normalized = str(code).strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append({"code": int(normalized) if normalized.isdigit() else normalized})
    return result


def _append_unique_text(sequence: list[str], value: object) -> None:
    normalized = str(value or "").strip()
    if normalized and normalized not in sequence:
        sequence.append(normalized)


def _append_unique_baseline_entry(sequence: list[dict], system_code: str, baseline_id: str) -> None:
    for entry in baseline_system_id_objects([system_code], [baseline_id]):
        if entry not in sequence:
            sequence.append(entry)


def _find_existing_origin_pkg(
    origin_pkgs: list,
    *,
    package: PackageRecord,
    package_info: PackageInfo,
    allow_missing: bool = False,
) -> tuple[int, dict] | None:
    expected_type = PKG_TYPE_MAP[(package.package_family, package.package_format)]
    candidates: dict[int, dict] = {}
    for index, origin_pkg in enumerate(origin_pkgs):
        if not isinstance(origin_pkg, dict):
            continue
        if package.origin_id and origin_pkg_id(origin_pkg) != package.origin_id:
            continue
        normalized = normalize_origin_pkg(origin_pkg, fallback_pkg_type=expected_type)
        if normalized["pkg_name"] not in ("", package_info.pkg_name):
            continue
        if normalized["pkg_version"] != package_info.pkg_version:
            continue
        kind = store_package_kind(normalized["pkgType"])
        if kind is None or kind[0] != package.package_family:
            continue
        if normalize_package_arch(normalized["pkg_arch"]) != normalize_package_arch(package_info.pkg_arch):
            continue
        if package.file_path.parts[:1] == ("online",) and package_info.sha256 and normalized["sha256"] != package_info.sha256:
            continue
        candidates[index] = normalized
    if len(candidates) == 1:
        return next(iter(candidates.items()))
    parts = package.file_path.parts
    if len(parts) >= 6 and parts[0] == "online" and parts[2].isdigit():
        index = int(parts[2])
        if index in candidates:
            return index, candidates[index]
    if allow_missing:
        return None
    raise ValidationError(
        f"无法定位线上安装包 {package_info.pkg_name} {package_info.pkg_version} "
        f"（{package_info.pkg_arch}），请重新打开应用后重试。"
    )


def _fully_replaced_online_keys(
    packages: Sequence[ValidatedPackage], package_family: str, *, uploaded_keys: Collection[str] | None = None,
) -> set[str]:
    new_scopes: set[tuple[str, str]] = set()
    online_scopes: dict[str, set[tuple[str, str]]] = {}
    for item in packages:
        key = item.package.package_key
        arch = normalize_package_arch(item.package_info.pkg_arch)
        scopes = {(arch, system_line_scope(package_family, target.sup_sys_code)) for target in item.targets}
        if item.package.file_path.parts[:1] == ("online",):
            online_scopes[key] = scopes
        elif uploaded_keys is None or key in uploaded_keys:
            new_scopes.update(scopes)
    return {key for key, scopes in online_scopes.items() if scopes and scopes <= new_scopes}


def _fit_values_from_origin_pkgs(origin_pkgs: list[dict]) -> tuple[list[str], list[str], list[str], list[str]]:
    system_codes: list[str] = []
    baseline_ids: list[str] = []
    unsupported_ids: list[str] = []
    arch_codes: list[str] = []
    for origin_pkg in origin_pkgs:
        normalized = normalize_origin_pkg(origin_pkg)
        for code in normalized.get("system_platform") or ():
            _append_unique_text(system_codes, code)
        for baseline_id in baseline_ids_from_value(normalized.get("baseline")):
            _append_unique_text(baseline_ids, baseline_id)
        for baseline_id in baseline_ids_from_value(normalized.get("unsupportBaseline")):
            _append_unique_text(unsupported_ids, baseline_id)
        _append_unique_text(arch_codes, normalized.get("pkg_arch"))
    return system_codes, baseline_ids, unsupported_ids, arch_codes


def _upload_time_label() -> str:
    now = datetime.now()
    return f"{now.year}-{now.month}-{now.day}  {now.hour}:{now.minute}:{now.second}  "


def _resolve_store_arch(arch: str) -> tuple[str, str]:
    try:
        option = resolve_store_arch(arch)
        return option.code, option.label
    except PlatformMappingError as exc:
        raise ValidationError(f"unsupported architecture: {arch}") from exc


def _get_system_lines(cache: CapabilityCache, package_family: str) -> dict[str, object]:
    if package_family == "deb":
        return cache.deb_system_lines
    if package_family == "linglong":
        return cache.linglong_system_lines
    raise ValidationError(f"unsupported package family: {package_family}")


def _assert_package_supported(package: PackageRecord) -> None:
    if (package.package_family, package.package_format) not in PKG_TYPE_MAP:
        raise ValidationError(
            f"unsupported package family/format: {package.package_family}/{package.package_format}"
        )


def _assert_target_supported(package_family: str, target: TargetRecord, capability_cache: CapabilityCache) -> None:
    system_lines = _get_system_lines(capability_cache, package_family)
    if target.sup_sys_code not in system_lines:
        raise ValidationError(f"unsupported system line for {package_family}: {target.sup_sys_code}")

    baseline_key = f"{package_family}:{target.sup_sys_code}"
    allowed_baselines = capability_cache.baseline_options.get(baseline_key, ())
    allowed_ids = {option.baseline_id for option in allowed_baselines}
    target_baseline_ids = _target_baseline_ids(target)
    for baseline_id in target_baseline_ids:
        if baseline_id not in allowed_ids:
            raise ValidationError(f"unsupported baseline for system line {target.sup_sys_code}: {baseline_id}")
    for baseline_id in target.unsupport_baseline_ids:
        if baseline_id not in allowed_ids:
            raise ValidationError(f"unsupported baseline for system line {target.sup_sys_code}: {baseline_id}")


def validate_release_group(
    app: AppRecord,
    release: ReleaseRecord,
    packages: tuple[PackageRecord, ...],
    targets_by_package: dict[str, tuple[TargetRecord, ...]],
    inspected_by_package: dict[str, PackageInfo],
    capability_cache: CapabilityCache,
    *,
    existing_app_detail: dict | None = None,
) -> ValidatedRelease:
    families = {package.package_family for package in packages}
    if len(families) != 1:
        raise ValidationError("release cannot mix deb and linglong packages")
    package_family = next(iter(families))

    system_lines = _get_system_lines(capability_cache, package_family)
    validated_packages: list[ValidatedPackage] = []
    assignments: dict[str, set[tuple[str, bool, str]]] = {}
    for package in packages:
        _assert_package_supported(package)
        package_info = inspected_by_package[package.package_key]
        if package_info.pkg_name != app.pkg_name:
            raise ValidationError(f"package name mismatch for {package.package_key}: {package_info.pkg_name}")
        inspected_arch_code, _inspected_arch_label = _resolve_store_arch(package_info.pkg_arch)
        if package.declared_arch:
            declared_arch_code, _declared_arch_label = _resolve_store_arch(package.declared_arch)
            if inspected_arch_code != declared_arch_code:
                raise ValidationError(f"declared arch mismatch for {package.package_key}")
        targets = targets_by_package.get(package.package_key, ())
        if not targets:
            raise ValidationError(f"package has no targets: {package.package_key}")
        allowed_lines = system_lines_for_arch(capability_cache, package_family, inspected_arch_code)
        online = package.file_path.parts[:1] == ("online",)
        for target in targets:
            _assert_target_supported(package_family, target, capability_cache)
            if not online and target.sup_sys_code not in allowed_lines:
                label = system_lines[target.sup_sys_code].label
                raise ValidationError(f"{package.file_path.name}（{package_info.pkg_arch}）当前不支持系统线 {label}。")
            owners = assignments.setdefault(system_line_scope(package_family, target.sup_sys_code), set())
            for other_arch, other_online, other_package_key in owners:
                if other_package_key == package.package_key:
                    continue
                if inspected_arch_code == other_arch and online != other_online:
                    # A local package takes over this range from an online package.
                    continue
                if inspected_arch_code == other_arch or "0" in (inspected_arch_code, other_arch):
                    label = system_lines[target.sup_sys_code].label
                    raise ValidationError(f"{package.file_path.name}（{package_info.pkg_arch}）的系统线 {label} 与其他安装包冲突。")
            owners.add((inspected_arch_code, online, package.package_key))
        validated_packages.append(
            ValidatedPackage(package=package, package_info=package_info, targets=targets)
        )

    if existing_app_detail is not None:
        origin_pkgs = list(extract_detail_data(existing_app_detail).get("app_origin_pkgs") or ())
        replaced_keys = _fully_replaced_online_keys(validated_packages, package_family)
        for item in validated_packages:
            if item.package.file_path.parts[:1] == ("online",) and item.package.package_key not in replaced_keys:
                _find_existing_origin_pkg(origin_pkgs, package=item.package, package_info=item.package_info)

    return ValidatedRelease(
        app=app,
        release=release,
        package_family=package_family,
        packages=tuple(validated_packages),
        system_line_labels={code: line.label for code, line in system_lines.items()},
    )


def build_release_payload(
    validated_release: ValidatedRelease,
    uploads_by_package: dict[str, UploadedFileRef],
    app_uploads: dict[str, UploadedFileRef | tuple[UploadedFileRef, ...]] | None,
    target_app_id: str,
    existing_app_detail: dict | None = None,
    existing_app_overrides: dict[str, object] | None = None,
    localized_lan_texts: dict[str, dict[str, str]] | None = None,
    desired_lans: tuple[str, ...] | None = None,
    developer_name: str = "",
    save_draft: bool = False,
    current_package_notes: dict[str, str] | None = None,
) -> dict:
    draft_id = draft_detail_id(existing_app_detail)
    if save_draft and not draft_id:
        raise ValidationError("请选择要保存的现有草稿。")
    fit_system_codes: list[str] = []
    fit_baseline_ids: list[str] = []
    fit_unsupported_ids: list[str] = []
    fit_arch_codes: list[str] = []
    origin_pkgs: list[dict] = []
    detail_data = extract_detail_data(existing_app_detail)
    existing_origin_pkgs = list(detail_data.get("app_origin_pkgs") or ())
    replaced_keys = _fully_replaced_online_keys(
        validated_release.packages, validated_release.package_family, uploaded_keys=uploads_by_package.keys(),
    )
    for index, validated_package in enumerate(validated_release.packages):
        package = validated_package.package
        package_info = validated_package.package_info
        upload_ref = uploads_by_package.get(package.package_key)
        if upload_ref is None:
            if existing_app_detail is None:
                raise ValidationError(f"package upload missing for {package.package_key}")
            match = _find_existing_origin_pkg(
                existing_origin_pkgs,
                package=package,
                package_info=package_info,
                allow_missing=package.package_key in replaced_keys,
            )
            if match is None:
                # All selected scopes have a replacement. Merge against the current store rows below.
                continue
            origin_index, origin_pkg = match
            origin_pkg["pkgChannel"] = origin_pkg.get("pkgChannel") or package.pkg_channel or None
            origin_pkg["sums"] = origin_pkg.get("sums", 0) or 0
            origin_pkg["upload_time"] = origin_pkg.get("upload_time") or _upload_time_label()
        else:
            origin_pkg = {
                "pkgType": PKG_TYPE_MAP[(package.package_family, package.package_format)],
                "pkg_mode": 0,
                "pkgChannel": package.pkg_channel or None,
                "sums": 0,
                "pkg_size": package_info.pkg_size,
                "sha256": package_info.sha256,
                "file_save_key": upload_ref.file_save_key,
                "progressPercent": 100,
                "upload_time": _upload_time_label(),
            }
        sup_sys_codes = [target.sup_sys_code for target in validated_package.targets]
        baseline_ids: list[str] = []
        baseline_entries: list[dict] = []
        unsupported_entries: list[dict] = []
        for target in validated_package.targets:
            for baseline_id in _target_baseline_ids(target):
                if baseline_id not in baseline_ids:
                    baseline_ids.append(baseline_id)
                _append_unique_baseline_entry(baseline_entries, target.sup_sys_code, baseline_id)
            for baseline_id in target.unsupport_baseline_ids:
                _append_unique_baseline_entry(unsupported_entries, target.sup_sys_code, baseline_id)
        unsupported_ids = [
            baseline_id for target in validated_package.targets for baseline_id in target.unsupport_baseline_ids
        ]
        arch_code, arch_label = _resolve_store_arch(package_info.pkg_arch)
        system_labels = [
            validated_release.system_line_labels.get(target.sup_sys_code, _target_display_label(target))
            for target in validated_package.targets
        ]
        for code in sup_sys_codes:
            if code not in fit_system_codes:
                fit_system_codes.append(code)
        for baseline_id in baseline_ids:
            if baseline_id not in fit_baseline_ids:
                fit_baseline_ids.append(baseline_id)
        for unsupported_id in unsupported_ids:
            if unsupported_id not in fit_unsupported_ids:
                fit_unsupported_ids.append(unsupported_id)
        if arch_code not in fit_arch_codes:
            fit_arch_codes.append(arch_code)
        origin_pkg.update(
            {
                "pkg_name": package_info.pkg_name,
                "pkg_version": package_info.pkg_version,
                "pkg_arch": arch_code,
                "pkgArch": arch_label,
                "index": index,
                "system_platform": sup_sys_codes,
                "supSys": ",".join(sup_sys_codes),
                "baseline": baseline_entries,
                "supBlineVer": ",".join(baseline_ids),
                "unsupportBaseline": unsupported_entries,
                "unsupportBlineVers": ",".join(unsupported_ids),
                "systemStr": " ".join(system_labels),
            }
        )
        if upload_ref is None:
            existing_origin_pkgs[origin_index] = origin_pkg
        else:
            origin_pkgs.append(origin_pkg)

    package_install_mode, fallback_pkg_type = (1, 11) if validated_release.package_family == "deb" else (2, 22)
    region_codes = _resolve_region_codes(validated_release.release.region)
    region_value = ",".join(str(code) for code in region_codes)
    cpu_clip_codes = getattr(validated_release.release, "cpu_clip_codes", None)
    motherboard_codes = getattr(validated_release.release, "motherboard_codes", None)
    if existing_app_detail is not None:
        overrides = existing_app_overrides or {}
        merged_origin_pkgs = merge_origin_pkgs(
            {"app_origin_pkgs": existing_origin_pkgs},
            origin_pkgs,
            system_line_labels=validated_release.system_line_labels,
            fallback_pkg_type=fallback_pkg_type,
        )
        release_note = validated_release.release.note
        package_notes = None
        if current_package_notes is not None:
            release_note = ""
            localized_lan_texts = {
                lan: {key: value for key, value in texts.items() if key != "update_desc"}
                for lan, texts in (localized_lan_texts or {}).items()
            }
            uploaded_keys = {upload.file_save_key for upload in uploads_by_package.values()}
            keys = ",".join(dict.fromkeys(
                pkg["file_save_key"] for pkg in merged_origin_pkgs if pkg.get("file_save_key") in uploaded_keys
            ))
            if keys:
                package_notes = {
                    lan: {"originPkgKeyStr": keys, "uptDesc": note}
                    for lan, note in current_package_notes.items() if note.strip()
                }
            else:
                for lan, note in current_package_notes.items():
                    if note.strip():
                        localized_lan_texts.setdefault(lan, {})["update_desc"] = note
        fit_system_codes, fit_baseline_ids, fit_unsupported_ids, fit_arch_codes = _fit_values_from_origin_pkgs(
            merged_origin_pkgs
        )
        app_info = {
            "app_lan_infos": build_reused_lan_infos(
                existing_app_detail,
                release_note=release_note,
                screenshot_uploads=(
                    tuple(app_uploads["screenshots"])
                    if app_uploads is not None and "screenshots" in app_uploads
                    else None
                ),
                icon_upload=(
                    app_uploads["icon"]
                    if app_uploads is not None and "icon" in app_uploads
                    else None
                ),
                name=(
                    str(overrides["app_name_zh"]).strip()
                    if "app_name_zh" in overrides and overrides["app_name_zh"] is not None
                    else None
                ),
                brief_info=(
                    str(overrides["short_desc_zh"]).strip()
                    if "short_desc_zh" in overrides and overrides["short_desc_zh"] is not None
                    else None
                ),
                desc_info=(
                    str(overrides["full_desc_zh"]).strip()
                    if "full_desc_zh" in overrides and overrides["full_desc_zh"] is not None
                    else None
                ),
                localized_texts=localized_lan_texts,
                desired_lans=desired_lans,
                developer_name=(
                    str(overrides["developer_name"]).strip()
                    if "developer_name" in overrides and overrides["developer_name"] is not None
                    else developer_name
                ),
                origin_pkgs=merged_origin_pkgs,
                new_package_notes=package_notes,
            ),
            "app_basic_info": build_reused_basic_info(
                existing_app_detail,
                package_install_mode=package_install_mode,
                region=region_value,
                category_id=(
                    int(overrides["category_id"])
                    if "category_id" in overrides and overrides["category_id"] is not None
                    else None
                ),
                website=(
                    str(overrides["website"]).strip()
                    if "website" in overrides and overrides["website"] is not None
                    else None
                ),
            ),
            "app_fit_info": build_reused_fit_info(
                existing_app_detail,
                fit_system_codes=fit_system_codes,
                fit_baseline_ids=fit_baseline_ids,
                fit_unsupported_ids=fit_unsupported_ids,
                fit_arch_codes=fit_arch_codes,
                region_codes=region_codes,
                fit_cpu_clip_codes=list(cpu_clip_codes) if cpu_clip_codes is not None else None,
                fit_motherboard_codes=list(motherboard_codes) if motherboard_codes is not None else None,
                replace_fit_values=True,
            ),
            "app_origin_pkgs": merged_origin_pkgs,
        }
    else:
        if not app_uploads:
            raise ValidationError("app uploads required for new app submission")
        app_info = {
            "app_lan_infos": build_reused_lan_infos(
                None,
                release_note=validated_release.release.note,
                screenshot_uploads=tuple(app_uploads["screenshots"]),
                icon_upload=app_uploads["icon"],
                localized_texts=localized_lan_texts
                or {
                    "zh_CN": {
                        "name": validated_release.app.app_name_zh,
                        "brief_info": validated_release.app.short_desc_zh,
                        "desc_info": validated_release.app.full_desc_zh,
                    }
                },
                desired_lans=desired_lans or ("zh_CN",),
                developer_name=developer_name,
            ),
            "app_basic_info": {
                "default_lan": "zh_CN",
                "pkg_mode": 0,
                "pkgInstallMode": package_install_mode,
                "inAppPayment": 0,
                "category_id": validated_release.app.category_id,
                "website": normalize_website_for_submit(validated_release.app.website),
                "region": region_value,
            },
            "app_fit_info": {
                "system_mode": [{"code": 1}],
                "baseline": baseline_id_objects(fit_baseline_ids),
                "unsupportBaseline": baseline_id_objects(fit_unsupported_ids),
                "system_platform": [{"code": code} for code in fit_system_codes],
                "region": [{"code": code} for code in region_codes],
                "arch": [{"code": code} for code in fit_arch_codes],
                "cpu_clip": _adapt_code_objects(cpu_clip_codes),
                "motherboard": _adapt_code_objects(motherboard_codes),
                "supWayland": 0,
            },
            "app_origin_pkgs": origin_pkgs,
        }
    payload = {
        "operate_type": int(DRAFT_STATUS) if save_draft else 52,
        "app_info": app_info,
    }
    if target_app_id:
        if not draft_id:
            payload["app_id"] = target_app_id
        if existing_app_detail is not None and not app_info["app_basic_info"].get("app_id"):
            app_info["app_basic_info"]["app_id"] = target_app_id
    return payload


def submit_grouped_release(
    client: AppStoreClient,
    validated_release: ValidatedRelease,
    app_uploads: dict[str, UploadedFileRef | tuple[UploadedFileRef, ...]] | None,
    uploads_by_package: dict[str, UploadedFileRef],
    target_app_id: str = "",
    existing_app_detail: dict | None = None,
    existing_app_overrides: dict[str, object] | None = None,
    localized_lan_texts: dict[str, dict[str, str]] | None = None,
    desired_lans: tuple[str, ...] | None = None,
    developer_name: str = "",
    save_draft: bool = False,
    current_package_notes: dict[str, str] | None = None,
) -> dict:
    developer_name = developer_name.strip()
    if existing_app_detail is None and not developer_name:
        dev_info = client.fetch_dev_info()
        developer_name = (
            str(dev_info.get("enterprise_name", "") or "").strip()
            or str(dev_info.get("dev_name", "") or "").strip()
            or str(dev_info.get("nick_name", "") or "").strip()
        )
    payload = build_release_payload(
        validated_release=validated_release,
        uploads_by_package=uploads_by_package,
        app_uploads=app_uploads,
        target_app_id=target_app_id,
        existing_app_detail=existing_app_detail,
        existing_app_overrides=existing_app_overrides,
        localized_lan_texts=localized_lan_texts,
        desired_lans=desired_lans,
        developer_name=developer_name,
        save_draft=save_draft,
        current_package_notes=current_package_notes,
    )
    draft_id = draft_detail_id(existing_app_detail)
    if draft_id:
        return client.update_draft(draft_id, payload)
    return client.submit_payload(payload)
