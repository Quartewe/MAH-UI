#   This file is part of MFW-ChainFlow Assistant.

#   MFW-ChainFlow Assistant is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published
#   by the Free Software Foundation, either version 3 of the License,
#   or (at your option) any later version.

#   MFW-ChainFlow Assistant is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with MFW-ChainFlow Assistant. If not, see <https://www.gnu.org/licenses/agpl-3.0.html>.

#   Contact: err.overflow@gmail.com
#   Copyright (C) 2024-2025  MFW-ChainFlow Assistant. All rights reserved.

"""
MFW-ChainFlow Assistant
MFW-ChainFlow Assistant 更新单元
作者:overflow65537
"""

from PySide6.QtCore import QThread, SignalInstance, QObject, Signal
from enum import Enum
from datetime import datetime
from time import perf_counter
import requests
from requests import Response, HTTPError
import json
import jsonc
import os
import re
import shutil
import sys
import tarfile
import zipfile
import hashlib
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Literal, Optional, TYPE_CHECKING, cast
from urllib.parse import unquote, urlparse

import platform

if TYPE_CHECKING:
    from app.core.core import ServiceCoordinator
    from app.common.config import QConfig

from app.utils.logger import logger
from app.common.config import cfg, Config
from app.utils.crypto import crypto_manager
from app.common.signal_bus import signalBus
from app.core.core import ServiceCoordinator
from hotfix_extract import (
    CFA_SETTING_FILENAME,
    LEGACY_UPDATE_FLAG_FILENAME,
    cfa_setting_update_flag,
    default_cfa_setting,
    read_cfa_setting,
)


# region 更新
class BaseUpdate(QThread):
    service_coordinator: Optional[ServiceCoordinator]
    stop_flag = False
    channel_map = {0: "stable", 1: "beta", 2: "alpha"}

    @staticmethod
    def _is_semantic_version_like(value: str) -> bool:
        return bool(
            re.match(
                r"^v?\d+(?:\.\d+){1,3}(?:[-._][0-9A-Za-z]+)*$",
                str(value or "").strip(),
                re.IGNORECASE,
            )
        )

    @classmethod
    def _version_equals(cls, left: str, right: str) -> bool:
        left_text = str(left or "").strip()
        right_text = str(right or "").strip()
        if not left_text or not right_text:
            return left_text == right_text

        # 语义化版本支持可选 v 前缀；自定义文本版本保持原样比较。
        if cls._is_semantic_version_like(left_text) and cls._is_semantic_version_like(
            right_text
        ):
            return left_text.lower().lstrip("v") == right_text.lower().lstrip("v")

        return left_text.lower() == right_text.lower()

    def get_proxy_data(self) -> dict | None:
        proxy_value = cfg.get(cfg.http_proxy)
        scheme = {0: "http", 1: "socks5"}.get(cfg.get(cfg.proxy))
        if not proxy_value or not scheme:
            return None
        proxies = {key: f"{scheme}://{proxy_value}" for key in ("http", "https")}
        logger.debug("使用代理配置: %s", proxies)
        return proxies

    def download_file(
        self, url, file_path, progress_signal: SignalInstance, use_proxies
    ) -> tuple[Path | None, str | None]:
        logger.info("  [下载] 开始下载文件...")
        logger.debug("  [下载] URL: %s", url[:100] if url else "N/A")
        logger.debug("  [下载] 保存路径: %s", file_path)

        need_clear_update = False
        error_message: str | None = None
        response = None
        final_path: Path | None = None
        if use_proxies:
            proxies = self.get_proxy_data()
            logger.debug("  [下载] 使用代理: %s", "是" if proxies else "否")
        else:
            proxies = None

        if os.path.exists("NO_SSL"):
            verify = False
            logger.debug("  [下载] 检测到NO_SSL文件，跳过SSL验证")
        else:
            verify = True

        def _derive_filename(resp: Response) -> str:
            disposition = resp.headers.get("content-disposition", "")
            filename_match = re.search(
                r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?',
                disposition,
                re.IGNORECASE,
            )
            if filename_match:
                filename = unquote(filename_match.group(1)).strip()
                if filename:
                    return filename

            parsed_name = Path(unquote(urlparse(resp.url or url).path)).name
            if parsed_name:
                lowered = parsed_name.lower()
                if lowered.endswith((".zip", ".tar.gz", ".tgz")):
                    return parsed_name

            return "update.zip"

        def _resolve_target_location(base_path: Path, filename: str) -> Path:
            is_dir = (base_path.exists() and base_path.is_dir()) or str(
                base_path
            ).endswith(os.sep)
            if is_dir:
                return base_path / filename
            return base_path

        try:
            logger.debug("  [下载] 发起请求...")
            response = requests.get(
                url, stream=True, verify=verify, timeout=10, proxies=proxies
            )
            response.raise_for_status()
            total_size = int(response.headers.get("content-length", 0))
            logger.info(
                "  [下载] 文件大小: %s 字节", total_size if total_size else "未知"
            )

            downloaded_size = 0
            last_log_percent = 0
            # 进度信号节流，减少 UI 重绘频率
            last_emit_time = perf_counter()
            last_emit_percent = 0
            if not final_path:
                filename = _derive_filename(response)
                target_path = Path(file_path)
                final_path = _resolve_target_location(target_path, filename)
            final_path.parent.mkdir(parents=True, exist_ok=True)
            with open(final_path, "wb") as file:
                for data in response.iter_content(chunk_size=4096):
                    if self.stop_flag:
                        logger.warning("  [下载] 收到停止信号，中断下载")
                        response.close()
                        error_message = self.tr("User cancelled")
                        if final_path and final_path.exists():
                            need_clear_update = True
                        break

                    downloaded_size += len(data)
                    file.write(data)
                    # 仅在百分比变化或间隔足够时才发射进度信号，避免过于频繁的 UI 更新
                    now = perf_counter()
                    percent = (
                        int(downloaded_size * 100 / total_size) if total_size > 0 else 0
                    )
                    if (
                        total_size == 0
                        or percent > last_emit_percent
                        or now - last_emit_time >= 0.25
                    ):
                        progress_signal.emit(downloaded_size, total_size)
                        last_emit_time = now
                        last_emit_percent = percent

                    # 每 10% 记录一次日志
                    if total_size > 0:
                        percent = int(downloaded_size * 100 / total_size)
                        if percent >= last_log_percent + 10:
                            logger.debug("  [下载] 进度: %d%%", percent)
                            last_log_percent = percent

            if not need_clear_update and not self.stop_flag:
                logger.info("  [下载] 下载完成，共 %d 字节", downloaded_size)
                return final_path, None
            if not error_message and self.stop_flag:
                error_message = self.tr("User cancelled")
            if not error_message and need_clear_update:
                error_message = self.tr("Download interrupted")
            if final_path and final_path.exists():
                final_path.unlink()
            return None, error_message
        except Exception as e:
            logger.exception(f"下载文件时出错{url} -> {file_path}\n{e}")
            error_message = f"{type(e).__name__}: {e}"
            if final_path and final_path.exists():
                final_path.unlink()
            return None, error_message
        finally:
            if response:
                response.close()

    def extract_archive(
        self,
        archive_path,
        extract_to,
        flatten_assets=False,
        *,
        classic_archives_only: bool = False,
    ) -> Path | None:
        target_path = Path(archive_path)
        normalized_name = target_path.name.lower()

        if classic_archives_only and not (
            normalized_name.endswith(".zip")
            or normalized_name.endswith(".tar.gz")
            or normalized_name.endswith(".tgz")
        ):
            logger.warning(
                "当前热更路径仅支持 zip 与 tar.gz/tgz: %s",
                target_path.name,
            )
            return None

        if normalized_name.endswith(".tar.gz") or normalized_name.endswith(".tgz"):
            archive_type = "tar"
        elif normalized_name.endswith(".zip"):
            archive_type = "zip"
        else:
            logger.warning(
                "未知压缩格式: %s，默认按照 zip 处理",
                target_path.name,
            )
            archive_type = "zip"

        return self._perform_archive_extraction(
            target_path, extract_to, flatten_assets, archive_type
        )

    def extract_zip(
        self,
        zip_file_path,
        extract_to,
        flatten_assets=False,
        *,
        classic_archives_only: bool = False,
    ):
        return self.extract_archive(
            zip_file_path,
            extract_to,
            flatten_assets,
            classic_archives_only=classic_archives_only,
        )

    def _perform_archive_extraction(
        self,
        archive_path: Path,
        extract_to: Path | str,
        flatten_assets: bool,
        archive_type: Literal["zip", "tar"],
    ) -> Path | None:
        extract_to_path = Path(extract_to)
        extract_to_path.mkdir(parents=True, exist_ok=True)

        def _normalize_parts(parts: tuple[str, ...]) -> tuple[str, ...]:
            return tuple(part for part in parts if part and part != ".")

        interface_names = {"interface.json", "interface.jsonc"}
        final_root: Path | None = None

        try:
            if archive_type == "zip":
                with zipfile.ZipFile(
                    archive_path, "r", metadata_encoding="utf-8"
                ) as archive:
                    members = archive.namelist()
                    interface_dir_parts = self._determine_interface_dir(
                        members, _normalize_parts, interface_names
                    )
                    self._extract_members_filtered(
                        archive,
                        members,
                        interface_dir_parts,
                        extract_to_path,
                        _normalize_parts,
                    )
                    final_root = self._resolve_final_root(
                        extract_to_path, interface_dir_parts
                    )
            elif archive_type == "tar":
                with tarfile.open(archive_path, "r:*") as archive:
                    members = archive.getmembers()
                    member_names = [member.name for member in members]
                    interface_dir_parts = self._determine_interface_dir(
                        member_names, _normalize_parts, interface_names
                    )
                    self._extract_members_filtered(
                        archive,
                        members,
                        interface_dir_parts,
                        extract_to_path,
                        _normalize_parts,
                    )
                    final_root = self._resolve_final_root(
                        extract_to_path, interface_dir_parts
                    )
            else:
                logger.error("不支持的 archive_type: %s", archive_type)
                return None

            if flatten_assets and final_root:
                self._normalize_assets_package(final_root)
            return final_root or extract_to_path
        except Exception as e:
            logger.exception("解压文件时出错 %s", e)
            return None

    def _determine_interface_dir(
        self,
        members: list[str],
        normalize: Callable[[tuple[str, ...]], tuple[str, ...]],
        interface_names: set[str],
    ) -> tuple[str, ...] | None:
        for member in members:
            member_path = PurePosixPath(member)
            if member_path.name.lower() in interface_names:
                return normalize(member_path.parent.parts)
        return None

    def _extract_members_filtered(
        self,
        archive: Any,
        members: list[Any],
        interface_dir_parts: tuple[str, ...] | None,
        extract_to_path: Path,
        normalize: Callable[[tuple[str, ...]], tuple[str, ...]],
    ) -> None:
        for member in members:
            member_name = member if isinstance(member, str) else member.name
            member_path = PurePosixPath(member_name)
            member_parts = normalize(member_path.parts)
            if (
                interface_dir_parts
                and member_parts[: len(interface_dir_parts)] != interface_dir_parts
            ):
                continue
            archive.extract(member, extract_to_path)

    def _resolve_final_root(
        self, extract_to_path: Path, interface_dir_parts: tuple[str, ...] | None
    ) -> Path:
        if interface_dir_parts:
            return extract_to_path.joinpath(*interface_dir_parts)
        return extract_to_path

    def _normalize_assets_package(self, extract_to):
        """
        针对只包含一个文件夹的资源包，将 assets 和 interface.json 平移到目标目录。
        检测到 change[s]?.json 后会直接返回，因为这类包已经在目标目录中。
        """
        target_path = Path(extract_to)
        if not target_path.exists():
            return

        change_markers = [
            target_path / name for name in ("change.json", "changes.json")
        ]
        if any(marker.exists() for marker in change_markers):
            return

        candidates = [
            entry
            for entry in target_path.iterdir()
            if entry.is_dir() and entry.name not in {"__MACOSX", ".DS_Store"}
        ]
        if len(candidates) != 1:
            return

        candidate_dir = candidates[0]
        interface_file = candidate_dir / "interface.json"
        if not interface_file.exists():
            return

        assets_src = candidate_dir / "assets"
        assets_dest = target_path / "assets"
        if assets_src.exists():
            if assets_dest.exists():
                shutil.rmtree(assets_dest)
            shutil.move(str(assets_src), str(assets_dest))

        interface_dest = target_path / "interface.json"
        if interface_dest.exists():
            interface_dest.unlink()
        shutil.move(str(interface_file), str(interface_dest))

        try:
            remaining = list(candidate_dir.iterdir())
            if not remaining:
                candidate_dir.rmdir()
        except Exception as cleanup_error:
            logger.debug(f"清理临时目录失败 {candidate_dir}: {cleanup_error}")

    def move_files(self, src, dst):
        """
        移动文件或文件夹。
        移动 src 到 dst。

        """
        try:
            shutil.copytree(src, dst, dirs_exist_ok=True)
            return True
        except Exception as e:
            logger.exception(f"移动文件时出错{src} -> {dst}")
            return False

    def _backup_file(self, target: Path, backup_target: Path) -> None:
        backup_target.parent.mkdir(parents=True, exist_ok=True)
        if backup_target.exists():
            if backup_target.is_dir():
                shutil.rmtree(backup_target)
            else:
                backup_target.unlink()
        shutil.copy2(target, backup_target)
        target.unlink()

    def _backup_directory(self, target: Path, backup_target: Path) -> None:
        backup_target.parent.mkdir(parents=True, exist_ok=True)
        if backup_target.exists():
            shutil.rmtree(backup_target)
        shutil.copytree(target, backup_target)
        shutil.rmtree(target)

    def _cleanup_targets(self, project_path: Path, relatives: list[Path]) -> None:
        for relative in sorted(relatives, key=lambda rel: len(rel.parts), reverse=True):
            target = project_path / relative
            if target.exists():
                try:
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                except Exception as cleanup_err:
                    logger.warning(f"恢复进程时清理 {target} 失败: {cleanup_err}")

    def _restore_from_backup(self, project_path: Path, backup_root: Path) -> None:
        if not backup_root.exists():
            return
        project_path.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(backup_root, project_path, dirs_exist_ok=True)
        except Exception as restore_err:
            logger.exception(f"备份恢复失败: {restore_err}")

    def _backup_model_dir(self, project_path: Path) -> Path | None:
        """
        备份项目内的 model 目录到临时位置，用于全量覆盖前的保留。
        """
        model_dir = project_path / "model"
        if not model_dir.exists() or not model_dir.is_dir():
            return None
        try:
            backup_root = Path.cwd() / "update"
            backup_root.mkdir(parents=True, exist_ok=True)
            backup_dir = backup_root / ".model_backup"
            if backup_dir.exists():
                shutil.rmtree(backup_dir)
            shutil.copytree(model_dir, backup_dir, dirs_exist_ok=True)
            logger.info("已备份 model 目录到临时位置: %s", backup_dir)
            return backup_dir
        except Exception as backup_err:
            logger.warning("备份 model 目录失败: %s", backup_err)
            return None

    def _restore_model_dir(self, project_path: Path, backup_dir: Path | None) -> None:
        """
        将备份的 model 目录还原到项目路径，若备份不存在则忽略。
        """
        if not backup_dir or not backup_dir.exists():
            return
        target = project_path / "model"
        try:
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(backup_dir, target, dirs_exist_ok=True)
            logger.info("已将 model 目录恢复到: %s", target)
        except Exception as restore_err:
            logger.warning("恢复 model 目录失败: %s", restore_err)

    def _cleanup_paths(self, paths: list[Path]) -> None:
        for path in paths:
            if not path.exists():
                continue
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
            except Exception as cleanup_err:
                logger.warning(f"清理 {path} 时失败: {cleanup_err}")

    def _cleanup_update_artifacts(
        self, download_dir: Path, zip_file_path: Path
    ) -> None:
        metadata_path = download_dir / "update_metadata.json"
        for path in (metadata_path, zip_file_path):
            try:
                if path.exists():
                    path.unlink()
                    logger.info("[步骤5] 清理更新数据: %s", path)
            except Exception as err:
                logger.debug("[步骤5] 清理更新数据失败: %s -> %s", path, err)

    def _strip_pipeline_dirs_from_hotfix(
        self, hotfix_root: Path, project_path: Path
    ) -> int:
        """
        从热更包中移除 pipeline 目录，避免覆盖本地自定义 pipeline。
        """
        removed_count = 0
        resource_list = self.interface.get("resource", [])
        processed_resources: set[Path] = set()

        for resource in resource_list:
            for resource_path_str in resource.get("path", []):
                resource_path = Path(
                    resource_path_str.replace("{PROJECT_DIR}", str(project_path))
                )
                if not resource_path.is_absolute():
                    resource_path = project_path / resource_path

                try:
                    relative_resource_path = resource_path.relative_to(project_path)
                except ValueError:
                    logger.debug("[步骤5] 跳过非项目内资源路径: %s", resource_path)
                    continue

                if relative_resource_path in processed_resources:
                    continue
                processed_resources.add(relative_resource_path)

                hotfix_resource_root = hotfix_root / relative_resource_path
                if not hotfix_resource_root.is_dir():
                    continue

                for pipeline_dir in hotfix_resource_root.rglob("pipeline"):
                    if not pipeline_dir.is_dir():
                        continue
                    try:
                        shutil.rmtree(pipeline_dir)
                        removed_count += 1
                        logger.debug(
                            "[步骤5] 已跳过热更中的 pipeline 目录: %s",
                            pipeline_dir,
                        )
                    except Exception as strip_err:
                        logger.warning(
                            "[步骤5] 移除热更中的 pipeline 目录失败: %s -> %s",
                            pipeline_dir,
                            strip_err,
                        )

        return removed_count

    def _normalize_hotfix_resource_layout(self, hotfix_root: Path) -> None:
        """
        统一热更包资源布局到 MAH 运行时约定：
        - index -> resource/index
        - image/model/pipeline -> resource/base/{image|model|pipeline}
        """
        if not hotfix_root or not hotfix_root.exists() or not hotfix_root.is_dir():
            return

        resource_root = hotfix_root / "resource"
        resource_root.mkdir(parents=True, exist_ok=True)
        base_root = resource_root / "base"
        base_root.mkdir(parents=True, exist_ok=True)

        index_src = hotfix_root / "index"
        if index_src.is_dir():
            shutil.copytree(index_src, resource_root / "index", dirs_exist_ok=True)
            shutil.rmtree(index_src)

        for dirname in ("image", "model", "pipeline"):
            src = hotfix_root / dirname
            if not src.is_dir():
                continue
            dst = base_root / dirname
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dst, dirs_exist_ok=True)
            shutil.rmtree(src)

    def _iter_effective_entries(self, root: Path) -> list[Path]:
        """列出用于判断更新类型的有效目录条目。"""
        if not root.exists() or not root.is_dir():
            return []
        ignored_names = {"__MACOSX", ".DS_Store"}
        entries = [
            entry
            for entry in root.iterdir()
            if entry.name not in ignored_names and not entry.name.startswith("._")
        ]
        return sorted(entries, key=lambda item: item.name.lower())

    def _resolve_payload_root(self, hotfix_root: Path) -> Path:
        """解析热更包真实内容根目录，兼容单层包装目录。"""
        payload_root = hotfix_root
        for _ in range(2):
            entries = self._iter_effective_entries(payload_root)
            if len(entries) == 1 and entries[0].is_dir():
                payload_root = entries[0]
                continue
            break
        return payload_root

    def _is_resource_package(self, payload_root: Path) -> bool:
        """判定资源更新包。

        历史上资源包可能在根目录附带说明文件（如 README / LICENSE），
        此处仅要求存在 image 与 index 两个目录，不再因额外文件误判为应用更新。
        """
        entries = self._iter_effective_entries(payload_root)
        if not entries:
            return False
        dir_names = {entry.name.lower() for entry in entries if entry.is_dir()}
        return {"image", "index"}.issubset(dir_names)

    def _apply_resource_hotfix(
        self, payload_root: Path, project_path: Path
    ) -> tuple[int, int, int, int]:
        """应用资源更新包：image -> resource/base/image，index -> resource/index。"""
        image_src = payload_root / "image"
        index_src = payload_root / "index"
        if not image_src.is_dir() or not index_src.is_dir():
            raise FileNotFoundError(
                f"资源更新包结构异常: image={image_src.is_dir()} index={index_src.is_dir()}"
            )

        image_dst = project_path / "resource" / "base" / "image"
        index_dst = project_path / "resource" / "index"
        image_dst.mkdir(parents=True, exist_ok=True)
        index_dst.mkdir(parents=True, exist_ok=True)

        logger.info("[步骤5][资源更新] 开始增量覆盖 image: %s -> %s", image_src, image_dst)
        image_applied, image_skipped = self._apply_hotfix_by_diff(image_src, image_dst)

        logger.info("[步骤5][资源更新] 开始覆盖 index: %s -> %s", index_src, index_dst)
        index_applied, index_skipped = self._apply_hotfix_by_diff(index_src, index_dst)

        return image_applied, image_skipped, index_applied, index_skipped

    def _file_sha256(self, file_path: Path) -> str:
        digest = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _normalize_relative_protected_dirs(
        self, protected_dirs: list[Path | str] | None
    ) -> list[Path]:
        """
        统一保护目录为相对 Path，兼容字符串输入，避免 `.parts` 类型异常。
        """
        normalized: list[Path] = []
        for raw in protected_dirs or []:
            if isinstance(raw, Path):
                candidate = raw
            elif isinstance(raw, str):
                stripped = raw.strip().replace("\\", "/")
                if not stripped:
                    continue
                candidate = Path(stripped)
            else:
                logger.debug("[步骤5] 忽略非法保护目录类型: %s", type(raw).__name__)
                continue

            if candidate.is_absolute():
                logger.debug("[步骤5] 忽略绝对保护目录（需相对路径）: %s", candidate)
                continue

            parts = tuple(part for part in candidate.parts if part and part != ".")
            if not parts:
                continue
            normalized.append(Path(*parts))

        return normalized

    def _apply_hotfix_by_diff(self, hotfix_root: Path, project_path: Path) -> tuple[int, int]:
        """
        按文件差异应用热更新：
        - 相同文件跳过
        - 新文件或内容变化文件才复制到目标目录
        返回 (应用文件数, 跳过文件数)
        """
        return self._apply_hotfix_by_diff_with_protection(
            hotfix_root,
            project_path,
            protected_dirs=None,
        )

    def _apply_hotfix_by_diff_with_protection(
        self,
        hotfix_root: Path,
        project_path: Path,
        protected_dirs: list[Path | str] | None,
    ) -> tuple[int, int]:
        """
        按文件差异应用热更新，并可按相对路径保护目录不被覆盖。
        """
        applied_count = 0
        skipped_count = 0
        protected = self._normalize_relative_protected_dirs(protected_dirs)

        for src_file in hotfix_root.rglob("*"):
            if not src_file.is_file():
                continue

            relative = src_file.relative_to(hotfix_root)
            if protected and self._is_under_any(relative, protected):
                skipped_count += 1
                continue
            target_file = project_path / relative

            should_apply = True
            if target_file.exists() and target_file.is_file():
                try:
                    should_apply = self._file_sha256(src_file) != self._file_sha256(target_file)
                except Exception as hash_err:
                    logger.debug("[步骤5] 文件哈希比对失败，按需覆盖: %s -> %s", target_file, hash_err)
                    should_apply = True

            if should_apply:
                target_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, target_file)
                applied_count += 1
            else:
                skipped_count += 1

        return applied_count, skipped_count

    def _log_hotfix_plan(
        self,
        hotfix_root: Path,
        project_path: Path,
        protected_dirs: list[Path | str] | None,
    ) -> None:
        protected = self._normalize_relative_protected_dirs(protected_dirs)
        file_count = 0
        protected_count = 0
        interface_files: list[str] = []

        for src_file in hotfix_root.rglob("*"):
            if not src_file.is_file():
                continue

            file_count += 1
            relative = src_file.relative_to(hotfix_root)
            if len(relative.parts) == 1 and relative.name.lower() in {
                "interface.json",
                "interface.jsonc",
            }:
                interface_files.append(relative.as_posix())
            if protected and self._is_under_any(relative, protected):
                protected_count += 1

        logger.info(
            "[步骤5] 热更预览: 文件=%s, 根接口=%s, 保护目录跳过=%s, 目标=%s",
            file_count,
            interface_files or "无",
            protected_count,
            project_path,
        )

    def _software_protected_dirs(self) -> list[Path]:
        """
        软件增量更新时保护不可被覆盖的目录。

        - resource/index, resource/base/image/{ar,character}: 由 mah_res 合并而来

        软件更新由等待主程序退出后的独立 onefile updater 执行，_internal
        必须允许随 MAH.exe 一起按差异更新。
        """
        return [
            Path("resource/index"),
            Path("resource/base/image/ar"),
            Path("resource/base/image/character"),
        ]

    def _sync_interface_version(self, bundle_path_obj: Path, version: str | None) -> bool:
        """同步 interface 版本号，仅用于应用更新。"""
        interface_paths = [
            bundle_path_obj / "interface.jsonc",
            bundle_path_obj / "interface.json",
        ]
        for path in interface_paths:
            if not path.exists():
                continue
            interface = self._read_config(str(path))
            if not interface:
                continue
            interface["version"] = version
            with open(path, "w", encoding="utf-8") as f:
                jsonc.dump(interface, f, indent=4, ensure_ascii=False)
            logger.info("[步骤5] 更新 %s 成功", path.name)
            return True
        logger.warning("[步骤5] 未找到可写入的 interface 文件，跳过版本号同步")
        return False

    def _sync_interface_resource_version(
        self, bundle_path_obj: Path, version: str | None
    ) -> bool:
        """同步 interface 资源版本号，用于资源更新。"""
        interface_paths = [
            bundle_path_obj / "interface.jsonc",
            bundle_path_obj / "interface.json",
        ]
        for path in interface_paths:
            if not path.exists():
                continue
            interface = self._read_config(str(path))
            if not interface:
                continue
            old_version = interface.get("resource_version", interface.get("version", "unknown"))
            interface["resource_version"] = version
            with open(path, "w", encoding="utf-8") as f:
                jsonc.dump(interface, f, indent=4, ensure_ascii=False)
            logger.info(
                "[步骤5] 更新 %s 资源版本成功 (%s -> %s)",
                path.name,
                old_version,
                version,
            )
            return True
        logger.warning("[步骤5] 未找到可写入的 interface 文件，跳过资源版本号同步")
        return False

    def _mark_pending_release_version(self, version: str) -> None:
        """标记有待展示的更新公告版本，供下次启动时弹出。仅对软件更新生效。"""
        if not version:
            return
        if self.update_target != "software":
            return
        try:
            raw_value = cfg.get(cfg.announcement) or ""
            try:
                parsed = json.loads(raw_value) if raw_value else {}
            except json.JSONDecodeError:
                parsed = {}
            if not isinstance(parsed, dict):
                parsed = {}
            parsed["pending_release_version"] = version
            cfg.set(cfg.announcement, json.dumps(parsed, ensure_ascii=False))
            logger.info("已标记更新公告待展示版本: %s", version)
        except Exception as exc:
            logger.warning("标记更新公告版本失败: %s", exc)

    def _write_update_metadata(
        self,
        download_dir: Path,
        source: str,
        mode: str,
        version: str | None,
        attempts: int,
        package_name: str,
    ) -> None:
        data = {
            "source": source,
            "mode": mode,
            "target": self.update_target,
            "version": str(version) if version else "",
            "package_name": package_name,
            "download_time": datetime.utcnow().isoformat() + "Z",
            "attempts": attempts,
        }
        metadata_path = download_dir / "update_metadata.json"
        try:
            with open(metadata_path, "w", encoding="utf-8") as f:
                jsonc.dump(data, f, indent=2, ensure_ascii=False)
            logger.info("已写入更新元数据: %s", metadata_path)
        except Exception as exc:
            logger.warning("记录更新元数据失败: %s", exc)

    def _is_under_any(self, relative: Path | str, parents: list[Path | str]) -> bool:
        if isinstance(relative, str):
            relative = Path(relative.replace("\\", "/"))

        relative_parts = tuple(part for part in relative.parts if part and part != ".")
        if not relative_parts:
            return False

        for parent in parents:
            if isinstance(parent, str):
                parent = Path(parent.replace("\\", "/"))
            parent_parts = tuple(part for part in parent.parts if part and part != ".")
            if not parent_parts:
                continue

            if len(parent_parts) > len(relative_parts):
                continue
            if relative_parts[: len(parent_parts)] == parent_parts:
                return True
        return False

    def remove_temp_files(self, *paths):
        for path in paths:
            if os.path.isdir(path):
                shutil.rmtree(path)
            elif os.path.isfile(path):
                os.remove(path)

    def Mirror_ckd(self) -> str:
        try:
            cdk_encrypted = cfg.get(cfg.Mcdk)
            if not cdk_encrypted:
                return ""
            decrypted = crypto_manager.decrypt_payload(cdk_encrypted)
            return decrypted.decode("utf-8")
        except Exception as e:
            logger.exception("获取ckd失败")
            return ""

    def _ssl_verify(self) -> bool:
        if os.path.exists("NO_SSL"):
            logger.debug("检测到NO_SSL文件，跳过SSL验证")
            return False
        return True

    def _request_with_error_handling(
        self,
        url: str,
        *,
        context_label: str,
        ssl_result: Dict,
        conn_result: Callable[[Exception], Dict],
        expect_status: bool = False,
        http_error_handler: Optional[
            Callable[[requests.exceptions.HTTPError], Dict]
        ] = None,
        proxies: Optional[dict] = None,
        headers: Optional[dict] = None,
    ):
        verify = self._ssl_verify()
        kwargs = {"timeout": 10, "verify": verify}
        if proxies is not None:
            kwargs["proxies"] = proxies
        if headers is not None:
            kwargs["headers"] = headers

        try:
            response = requests.get(url, **kwargs)
            if expect_status:
                response.raise_for_status()
        except requests.exceptions.SSLError as e:
            logger.error(f"{context_label}更新检查失败（SSL错误）: {e}")
            return ssl_result
        except requests.exceptions.HTTPError as e:
            if http_error_handler:
                return http_error_handler(e)
            logger.error(f"{context_label}更新检查失败（HTTP错误）: {e}")
            return {
                "status": "failed",
                "msg": self.tr("Update check failed HTTP error,code: ") + str(e),
            }
        except (
            requests.ConnectionError,
            requests.Timeout,
            requests.RequestException,
        ) as e:
            logger.error(f"{context_label}更新检查失败（连接错误）: {e}")
            return conn_result(e)

        return response

    def _github_http_error_handler(self, error: requests.exceptions.HTTPError) -> Dict:
        if error.response and error.response.status_code == 403:
            logger.warning("GitHub API请求被限制")
            return {
                "status": "failed",
                "msg": self.tr(
                    "GitHub API request limit exceeded,please try again later"
                ),
            }
        logger.error(f"GitHub更新检查失败（HTTP错误）: {error}")
        return {
            "status": "failed",
            "msg": self.tr("Github Update check failed HTTP error,code: ") + str(error),
        }

    def _github_request_headers(self) -> dict[str, str] | None:
        """根据配置构建 GitHub API 请求头以使用授权令牌。"""
        token = cfg.get(cfg.github_api_key)
        if not token:
            return None
        try:
            token_str = crypto_manager.decrypt_text(
                token, fallback_to_plaintext=True
            ).strip()
        except Exception as exc:
            logger.warning("读取 GitHub API Key 失败: %s", exc)
            return None
        if not token_str:
            return None
        return {
            "Authorization": f"token {token_str}",
            "Accept": "application/vnd.github.v3+json",
        }

    def _mirror_response(self, url):
        """
        处理镜像源（MirrorChyan）的GET请求并返回响应。
        """
        return self._request_with_error_handling(
            url,
            context_label="镜像源",
            ssl_result={
                "status": "failed_info",
                "msg": self.tr("MirrorChyan Update check failed SSL error"),
            },
            conn_result=lambda e: {
                "status": "failed_info",
                "msg": "Mirror ERROR"
                + "\n"
                + str(e)
                + "\n"
                + self.tr("switching to Github download"),
            },
        )

    def _github_response(self, url):
        """
        处理GitHub的GET请求并返回响应。
        """
        return self._request_with_error_handling(
            url,
            context_label="GitHub",
            expect_status=True,
            proxies=self.get_proxy_data(),
            ssl_result={
                "status": "failed",
                "msg": self.tr("Github Update check failed SSL error"),
            },
            http_error_handler=self._github_http_error_handler,
            headers=self._github_request_headers(),
            conn_result=lambda e: {
                "status": "failed",
                "msg": "Github ERROR" + "\n" + str(e),
            },
        )

    def mirror_check(
        self,
        res_id: str,
        cdk: str,
        version: str,
        os_type: Optional[str] = None,
        arch: Optional[str] = None,
        channel: Optional[str] = "stable",
    ) -> Dict:
        """if multiplatform is True:
            logger.debug("检查到agent字段,使用多平台更新")
            url = f"https://mirrorchyan.com/api/resources/{res_id}/latest?current_version={version}&cdk={cdk}&os={os_type}&arch={arch}&channel={channel}&user_agent=MFW_PyQt6"
        else:
            url = f"https://mirrorchyan.com/api/resources/{res_id}/latest?current_version={version}&cdk={cdk}&channel={channel}&user_agent=MFW_PyQt6
        """
        url = f"https://mirrorchyan.com/api/resources/{res_id}/latest?current_version={version}&cdk={cdk}&os={os_type}&arch={arch}&channel={channel}&user_agent=MFW_PyQt6"

        response = self._mirror_response(url)
        if isinstance(response, dict):
            return response  # 返回错误信息给run方法
        mirror_data: Dict[str, Any] = response.json()
        code = mirror_data.get("code")
        mirror_msg = str(mirror_data.get("msg", ""))
        switch_msg = self.tr("switching to Github download")
        error_translations = {
            1001: self.tr("INVALID_PARAMS"),
            7001: self.tr("KEY_EXPIRED"),
            7002: self.tr("KEY_INVALID"),
            7003: self.tr("RESOURCE_QUOTA_EXHAUSTED"),
            7004: self.tr("KEY_MISMATCHED"),
            8001: self.tr("RESOURCE_NOT_FOUND"),
            8002: self.tr("INVALID_OS"),
            8003: self.tr("INVALID_ARCH"),
            8004: self.tr("INVALID_CHANNEL"),
        }
        if isinstance(code, int) and code not in [None, 0]:
            msg_value = error_translations.get(code, self.tr("Unknown error"))
            logger.warning(f"更新检查失败: {mirror_msg}")
            if code in [7001, 7002, 7003, 7004]:  # 这些错误不会影响更新检查
                mirror_data.update(
                    {
                        "status": "failed_info",
                        "msg": error_translations[code] + "\n" + switch_msg,
                    }
                )
            else:
                return {
                    "status": "failed_info",
                    "msg": msg_value + "\n" + switch_msg,
                }

        data: dict[str, Any] = mirror_data.get("data", {})
        cdk_expired_time = data.get("cdk_expired_time")
        if isinstance(cdk_expired_time, int) and cdk_expired_time > 0:
            cfg.set(cfg.cdk_expired_time, cdk_expired_time)
        if data is not None and self._version_equals(data.get("version_name", ""), version):
            return {"status": "no_need", "msg": self.tr("current version is latest")}
        return mirror_data

    def github_check(self, project_url: str, version: str, *, channel: str = "stable"):
        """
        检查 GitHub 上的更新。

        channel 用于从 /releases 列表端点中按 alpha/beta/stable 筛选预发布版本。
        """
        logger.info(f"开始GitHub更新检查: {project_url}")
        response = None
        try:
            response = self._github_response(project_url)
            if isinstance(response, dict):
                logger.warning(f"GitHub请求失败: {response.get('msg')}")
                return response

            raw_data = response.json()

            # /releases 返回列表，/releases/latest 返回单个对象
            if isinstance(raw_data, list):
                update_dict = self._pick_release_by_channel(raw_data, channel)
                if update_dict is None:
                    logger.info("GitHub: 未找到匹配频道 %s 的 release", channel)
                    return {
                        "status": "no_need",
                        "msg": self.tr("current version is latest"),
                    }
            else:
                update_dict: dict[str, dict] | dict[str, str] = raw_data

            logger.debug(f"GitHub响应数据: {jsonc.dumps(update_dict, indent=2)}")

            if "message" in update_dict and isinstance(update_dict["message"], str):
                error_msg = self.tr("GitHub API ERROR: ") + update_dict["message"]
                logger.error(error_msg)
                return {"status": "failed", "msg": error_msg}

            if self._version_equals(update_dict.get("tag_name", None), version):
                logger.info("当前已是最新版本")
                return {
                    "status": "no_need",
                    "msg": self.tr("current version is latest"),
                }

            return update_dict
        except jsonc.JSONDecodeError as e:
            if isinstance(response, Response):
                logger.exception(f"GitHub响应解析失败: {response.text[:200]}\n{e}")
            else:
                logger.exception(f"GitHub响应解析失败: 未收到响应\n{e}")
            return {"status": "failed", "msg": "Invalid GitHub response"}
        except Exception as e:
            logger.exception(f"GitHub检查过程中发生未预期错误{e}")
            return {"status": "failed", "msg": str(e)}

    @staticmethod
    def _pick_release_by_channel(releases: list[dict], channel: str) -> dict | None:
        """从 releases 列表中按频道筛选第一个匹配的 release。

        - stable: 跳过 tag_name 含 "-alpha" 或 "-beta" 的预发布
        - beta: 跳过含 "-alpha" 的，接受含 "-beta" 的
        - alpha: 全部接受
        """
        for release in releases:
            tag = str(release.get("tag_name", "") or "").lower()
            if channel == "stable":
                if "-alpha" in tag or "-beta" in tag:
                    continue
            elif channel == "beta":
                if "-alpha" in tag:
                    continue
            return release
        return None

    def clear_change(self, target_path):
        # 清理旧文件
        bundle_path = self._get_bundle_path()
        if not bundle_path:
            logger.error("无法获取 bundle 路径，无法执行清理操作")
            return {
                "status": "failed_info",
                "msg": "Bundle path not found",
            }

        change_data_path = os.path.join(target_path, "changes.json")
        try:
            if os.path.exists(change_data_path):

                change_data = self._read_config(change_data_path).get("deleted", [])
                logger.info(f"需要清理 {len(change_data)} 个文件")

                for file in change_data:
                    if "install" in file[:10]:
                        file_path = file.replace("install", bundle_path, 1)
                    elif "resource" in file[:10]:
                        file_path = file.replace(
                            "resource", f"{bundle_path}/resource", 1
                        )
                    else:
                        logger.error(f"未知文件格式: {file}")
                        continue

                    logger.debug(f"尝试删除: {file_path}")
                    if os.path.exists(file_path):
                        try:
                            if os.path.isdir(file_path):
                                shutil.rmtree(file_path)
                            else:
                                os.remove(file_path)
                        except Exception as e:
                            logger.error(f"删除失败 [{file_path}]: {str(e)}")
            else:
                logger.warning("未找到 changes.json 文件,执行全部清理")
                shutil.rmtree(bundle_path)

        except Exception as e:
            logger.exception("清理旧文件时发生错误")
            return {
                "status": "failed_info",
                "msg": self.tr("Failed to clean up temporary files"),
            }

    def _get_bundle_path(self) -> str | None:
        """安全获取当前 bundle 路径"""
        if not self.service_coordinator:
            logger.error("service_coordinator 未初始化")
            return None
        try:
            config = self.service_coordinator.config_service.get_current_config()
            bundle_path = (
                self.service_coordinator.config_service.get_bundle_path_for_config(
                    config
                )
                or ""
            )
            if not bundle_path:
                logger.error("未能获取当前 bundle 路径")
                return None
            return bundle_path
        except FileNotFoundError as e:
            logger.warning(f"当前 bundle 配置不存在: {e}")
            return None
        except Exception as e:
            logger.error(f"获取 bundle 路径失败: {e}")
            return None

    def _read_local_update_flag(self) -> str | None:
        bundle_path = self._get_bundle_path()
        if not bundle_path:
            return None
        setting = read_cfa_setting(bundle_path)
        if setting is None:
            logger.warning(
                "本地热更新配置不存在或无效（%s / %s）",
                CFA_SETTING_FILENAME,
                LEGACY_UPDATE_FLAG_FILENAME,
            )
            return None
        return cfa_setting_update_flag(setting)

    def _try_fetch_remote_cfa_setting(self, url: str) -> dict[str, Any] | None:
        proxies = self.get_proxy_data()
        response = None
        try:
            response = requests.get(
                url, timeout=10, verify=self._ssl_verify(), proxies=proxies
            )
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict) and "update_flag" in data:
                return data
            logger.warning("远端 %s 格式无效 (%s)", CFA_SETTING_FILENAME, url)
            return None
        except HTTPError as exc:
            status = exc.response.status_code if exc.response else None
            if status == 404:
                logger.debug("远端 %s 不存在 (%s)", CFA_SETTING_FILENAME, url)
                return None
            logger.error("远端 %s 获取失败 (%s): %s", CFA_SETTING_FILENAME, url, exc)
            return None
        except (requests.RequestException, ValueError) as exc:
            logger.error("远端 %s 获取失败 (%s): %s", CFA_SETTING_FILENAME, url, exc)
            return None
        finally:
            if response:
                response.close()

    def _try_fetch_remote_legacy_update_flag(self, url: str) -> str | None:
        proxies = self.get_proxy_data()
        response = None
        try:
            response = requests.get(
                url, timeout=10, verify=self._ssl_verify(), proxies=proxies
            )
            response.raise_for_status()
            return response.text.strip()
        except HTTPError as exc:
            status = exc.response.status_code if exc.response else None
            if status == 404:
                logger.debug("远端 %s 不存在 (%s)", LEGACY_UPDATE_FLAG_FILENAME, url)
                return None
            logger.error(
                "远端 %s 获取失败 (%s): %s",
                LEGACY_UPDATE_FLAG_FILENAME,
                url,
                exc,
            )
            return None
        except requests.RequestException as exc:
            logger.error(
                "远端 %s 获取失败 (%s): %s",
                LEGACY_UPDATE_FLAG_FILENAME,
                url,
                exc,
            )
            return None
        finally:
            if response:
                response.close()

    def _fetch_remote_update_setting(
        self,
        cfa_setting_url: str | None,
        legacy_update_flag_url: str | None = None,
    ) -> dict[str, Any]:
        if cfa_setting_url:
            setting = self._try_fetch_remote_cfa_setting(cfa_setting_url)
            if setting is not None:
                return setting

        if legacy_update_flag_url:
            legacy_flag = self._try_fetch_remote_legacy_update_flag(
                legacy_update_flag_url
            )
            if legacy_flag is not None:
                logger.info("远端使用旧版 %s 作为热更新配置", LEGACY_UPDATE_FLAG_FILENAME)
                return {"update_flag": legacy_flag}

        logger.warning(
            "远端热更新配置不可用（%s / %s），使用默认 update_flag",
            CFA_SETTING_FILENAME,
            LEGACY_UPDATE_FLAG_FILENAME,
        )
        return default_cfa_setting()

    def check_for_hotfix(
        self,
        cfa_setting_url: str | None,
        legacy_update_flag_url: str | None = None,
    ) -> bool:
        local_flag = self._read_local_update_flag()
        if local_flag is None:
            return False

        remote_setting = self._fetch_remote_update_setting(
            cfa_setting_url,
            legacy_update_flag_url,
        )
        remote_flag = cfa_setting_update_flag(remote_setting)
        if remote_flag is None:
            return False

        return local_flag == remote_flag

    def _read_config(self, paths: str) -> Dict:
        """读取指定路径的JSON配置文件。

        Args:
            paths (str): 配置文件的路径。

        Returns:
            dict: 如果文件存在，返回解析后的字典

        """

        if isinstance(paths, str) and os.path.exists(paths):
            with open(paths, "r", encoding="utf-8") as MAA_Config:
                import jsonc

                MAA_data = jsonc.load(MAA_Config)
                return MAA_data
        else:
            return {}


# endregion


class Update(BaseUpdate):

    FORCE_FULL_DOWNLOAD_VERSION = "v0.0.1"

    # 当以“仅检查更新”模式运行时，用于在检查完成后返回结果
    check_result_ready = Signal(dict)

    def __init__(
        self,
        service_coordinator: Optional[ServiceCoordinator],
        stop_signal: SignalInstance,
        progress_signal: SignalInstance,
        info_bar_signal: SignalInstance,
        interface: dict[str, Any],
        force_full_download: bool = False,
        *,
        check_only: bool = False,
        suppress_info_bar: bool = False,
        update_target: str = "resource",
        resource_repo_override: str | None = None,
    ):
        """
        更新器核心对象。

        - 正常模式（check_only=False）: 调用 start()/run() 会执行完整更新流程。
        - 仅检查模式（check_only=True）: 调用 start()/run() 只会检查是否有更新，
          不会下载或应用更新，结果通过 check_result_ready 信号返回。

        Args:
            service_coordinator: 服务协调器（可选，用于获取 bundle 路径等）
            stop_signal: 停止信号
            progress_signal: 进度信号
            info_bar_signal: 信息栏信号
            interface: 接口配置字典，包含项目信息（name, version, github/url, mirrorchyan_rid 等）
            force_full_download: 是否强制完整下载
            check_only: 是否仅检查更新
            update_target: 更新目标，"software" 或 "resource"
            resource_repo_override: 资源更新仓库覆盖地址（仅 resource 更新目标生效）
        """
        super().__init__()
        self.service_coordinator = service_coordinator
        self.stop_signal = stop_signal
        self.progress_signal = progress_signal
        self.info_bar_signal = info_bar_signal
        self.force_full_download = force_full_download
        self.check_only = check_only
        self.suppress_info_bar = suppress_info_bar
        self._last_check_error: str | None = None
        self._check_no_update = False
        self.update_target = "software" if update_target == "software" else "resource"

        # 从 interface 中获取参数
        self.interface = interface or {}
        self.project_name = self.interface.get("name", "")
        if self.update_target == "resource":
            current_version_raw = self.interface.get(
                "resource_version",
                self.interface.get("version", "v1.0.0"),
            )
        else:
            current_version_raw = self.interface.get("version", "v1.0.0")
        self.current_version = str(current_version_raw or "v1.0.0")

        # 若软件版本号被历史异常写成资源标签（如“约会任务#260414”），
        # 回退到已知软件版本，避免每次启动都误判“发现新版本”。
        if self.update_target == "software":
            version_pattern = re.compile(
                r"^v?\d+(?:\.\d+){1,3}(?:[-._][0-9A-Za-z]+)*$",
                re.IGNORECASE,
            )
            if not version_pattern.match(self.current_version):
                fallback_version = cfg.get(cfg.latest_update_version)
                if not fallback_version:
                    try:
                        from app.common.__version__ import __version__ as ui_version

                        fallback_version = ui_version
                    except Exception:
                        fallback_version = "v1.0.0"
                logger.warning(
                    "检测到异常软件版本号: %s，回退到 %s",
                    self.current_version,
                    fallback_version,
                )
                self.current_version = str(fallback_version or "v1.0.0")

        self.software_url = self.interface.get(
            "software_github",
            self.interface.get("github", self.interface.get("url", "")),
        )
        self.resource_url = self.interface.get(
            "resource_github",
            self.interface.get("github", self.interface.get("url", "")),
        )
        if self.update_target == "resource" and isinstance(resource_repo_override, str):
            override = resource_repo_override.strip()
            if override:
                self.resource_url = override
        self.url = self.software_url if self.update_target == "software" else self.resource_url
        self.current_res_id = (
            "" if self.update_target == "software" else self.interface.get("mirrorchyan_rid", "")
        )

        # 从配置中获取 mirror_cdk
        self.mirror_cdk = self.Mirror_ckd()

        # 从配置中获取更新通道
        channel_value = cfg.get(cfg.resource_update_channel)
        self.current_channel_enum = self._normalize_channel(channel_value)
        self.current_channel = self.current_channel_enum.name.lower()

        # 从系统自动检测操作系统和架构
        self.current_os_type = self._normalize_os_type(sys.platform)
        self.current_arch = self._normalize_arch(platform.machine())

        # 其他运行时参数
        self.latest_update_version = self.current_version
        self.download_url: str | None = None
        self.release_note: str = ""
        self.download_attempts: int = 0
        self.version_name: str | None = None
        # 防止重复运行的标记
        self._is_running: bool = False

    def _begin_check_state(self) -> None:
        self._last_check_error = None
        self._check_no_update = False

    def _mark_check_no_update(self) -> None:
        self._check_no_update = True
        self._last_check_error = None

    def _record_check_error(self, message: str | None) -> None:
        if message:
            self._last_check_error = str(message)

    def _stop_after_check_failure(self, update_info) -> None:
        if update_info is False and self._check_no_update:
            return self._stop_with_notice(0, "info", self.tr("Already up to date"))
        return self._stop_with_notice(
            0, "error", self._last_check_error or self.tr("Download failed")
        )

    def _stop_for_missing_bundle(self) -> None:
        name = str(self.interface.get("name", "") or "").strip()
        message = self.tr(
            'Unable to apply the update because bundle "{name}" was not found in the configuration.\n\n'
            'The interface.name field may not match the bundle key in multi_config.json. '
            'Please verify the bundle settings and try again.'
        ).format(name=name or "?")
        logger.warning("Bundle 配置不存在: interface.name=%s", name)
        return self._stop_with_notice(0, "error", message)

    def _latest_version_config_item(self):
        if self.update_target == "resource":
            return cfg.latest_resource_update_version
        return cfg.latest_update_version

    def _save_latest_update_version(self, version: str) -> None:
        cfg.set(self._latest_version_config_item(), version)

    def _normalize_channel(self, value) -> Config.UpdateChannel:
        """Convert stored channel value into a valid UpdateChannel enum."""
        try:
            return cfg.UpdateChannel(int(value))
        except (ValueError, TypeError):
            logger.warning("配置的更新通道非法，默认降级为 stable。value=%s", value)
            return cfg.UpdateChannel.STABLE

    def _normalize_os_type(self, value: Optional[str]) -> str:
        normalized = (value or "").lower()
        if normalized.startswith("win"):
            return "win"
        if normalized.startswith("linux"):
            return "linux"
        if normalized.startswith("darwin") or normalized.startswith("mac"):
            return "macos"
        logger.warning(
            "检测到未知操作系统标识 %s，默认归类为 linux",
            value,
        )
        return "linux"

    def _normalize_arch(self, value: Optional[str]) -> str:
        normalized = (value or "").lower()
        if normalized in {"x86_64", "amd64"}:
            return "x86_64"
        if normalized in {"aarch64", "arm64"}:
            return "aarch64"
        logger.warning(
            "检测到未知架构标识 %s，默认归类为 x86_64",
            value,
        )
        return "x86_64"

    def _init_run_context(self, ui_mode: bool = False) -> None:
        """
        初始化一次本次 run 所需的运行时上下文参数。

        注意：主要参数已在 __init__ 中初始化，此方法仅重置运行时状态。

        ui_mode=True 时，用于 UI 自更新（版本/资源ID/GitHub 地址与 bundle 资源不同）。
        """
        # 重置运行时状态
        self.latest_update_version = (
            cfg.get(self._latest_version_config_item()) or self.current_version
        )
        self.download_url = None
        self.release_note = ""
        self.download_attempts = 0
        self.version_name = None

        # 打印本次更新/检查使用的关键上下文信息
        logger.info("=" * 50)
        logger.info("开始更新流程")

        if ui_mode:
            # UI 自更新：使用程序自身的信息
            from app.common.__version__ import __version__

            logger.info("当前版本(UI): %s", __version__)
            logger.info("资源ID(UI): %s", "MFW-PyQt6")
            logger.info(
                "GitHub URL(UI): %s", "https://github.com/overflow65537/MFW-PyQt6"
            )
        else:
            # 资源/bundle 更新：使用 interface 中的配置
            logger.info("当前版本: %s", self.current_version)
            logger.info("资源ID: %s", self.current_res_id)
            logger.info("GitHub URL: %s", self.url)

        logger.info("=" * 50)

    def run(self):
        """
        线程入口。

        - 正常模式: 执行完整更新流程。
        - 仅检查模式: 只检查是否有更新，并通过 check_result_ready 返回结果。
        """
        # 防止多次重复运行（包括误调用 run 或多次 start）
        if self._is_running:
            logger.warning("检测到更新线程重复运行请求，本次调用将被忽略")
            return

        self._is_running = True
        # 从配置中获取 mirror_cdk
        self.mirror_cdk = self.Mirror_ckd()
        try:
            # 每次运行前按当前配置初始化上下文（包括 interface / 频道 / 版本 等）
            self._init_run_context()
            if self.check_only and not cfg.get(cfg.multi_resource_adaptation):
                logger.info("以仅检查模式运行更新器（check_only=True）")
                self._run_check_only()
            elif self.check_only:
                logger.info("以仅检查模式运行更新器（check_only=True）")
                self._run_check_only()
            elif cfg.get(cfg.multi_resource_adaptation):
                logger.info("运行UI更新")
                self._run_ui_update()
            else:
                logger.info("以正常模式运行更新器")
                self._run_normal()
        finally:
            self._is_running = False

    def _run_check_only_ui(self) -> None:
        """
        仅检查模式UI更新。
        """
        logger.info("以仅检查模式运行更新器（check_only=True）")
        if not self.service_coordinator:
            logger.warning("service_coordinator 未初始化，无法执行更新检查")
            self.check_result_ready.emit(
                {
                    "enable": False,
                    "status": "failed",
                    "error": self.tr("Service is not ready, cannot check for updates"),
                    "source": "",
                    "download_url": "",
                    "release_note": "",
                    "latest_update_version": "",
                }
            )
            return
        # fetch_download_url=False 只检查版本/元数据，不解析完整下载资源
        result = self.check_ui_update(fetch_download_url=False)
        result_info = result if isinstance(result, dict) else {}
        result_data: dict = {
            "enable": bool(result),
            "status": "failed" if self._last_check_error else ("no_update" if self._check_no_update else "available"),
            "error": self._last_check_error or "",
            "source": result_info.get("source", ""),
            "download_url": result_info.get("url", ""),
            "release_note": self.release_note or "",
            "latest_update_version": self.latest_update_version or "",
        }
        self.check_result_ready.emit(result_data)

    def _run_check_only(self) -> None:
        """
        检查结果通过 `check_result_ready` 信号返回。
        """
        logger.info("以仅检查模式运行更新器（check_only=True）")
        if not self.service_coordinator:
            logger.warning("service_coordinator 未初始化，无法执行更新检查")
            self.check_result_ready.emit(
                {
                    "enable": False,
                    "status": "failed",
                    "error": self.tr("Service is not ready, cannot check for updates"),
                    "source": "",
                    "download_url": "",
                    "release_note": "",
                    "latest_update_version": "",
                }
            )
            return

        # fetch_download_url=False 只检查版本/元数据，不解析完整下载资源
        result = self.check_update(fetch_download_url=False)
        result_info = result if isinstance(result, dict) else {}
        result_data: dict = {
            "enable": bool(result),
            "status": "failed" if self._last_check_error else ("no_update" if self._check_no_update else "available"),
            "error": self._last_check_error or "",
            "source": result_info.get("source", ""),
            "download_url": result_info.get("url", ""),
            "release_note": self.release_note or "",
            "latest_update_version": self.latest_update_version or "",
        }
        self.check_result_ready.emit(result_data)

    def _run_ui_update(self) -> None:
        """
        多资源适配模式 UI 更新。
        """
        self.stop_flag = False
        if not self.service_coordinator:
            logger.error("service_coordinator 未初始化，无法执行更新")
            return self._stop_with_notice(0, "error", self.tr("Service is not ready, cannot check for updates"))

        # 步骤1: 检查更新
        logger.info("[步骤1] 开始检查更新...")
        self._emit_info_bar("info", self.tr("Checking for updates..."))
        update_info = self.check_ui_update()

        download_url = update_info.get("url") if isinstance(update_info, dict) else None
        download_source = (
            update_info.get("source") if isinstance(update_info, dict) else "unknown"
        )

        hotfix = (
            update_info.get("update_type") == "incremental"
            if isinstance(update_info, dict)
            else None
        )

        if not download_url:
            return self._stop_after_check_failure(update_info)

        logger.info("[步骤1] 检查完成: 发现新版本 %s", self.latest_update_version)
        logger.info("[步骤1] 下载来源: %s", download_source)
        logger.info("[步骤1] 下载地址: %s", str(download_url)[:100])

        self._emit_info_bar("info", self.tr("Preparing to download update..."))

        download_dir = Path.cwd() / "update" / "new_version"
        download_dir.mkdir(parents=True, exist_ok=True)
        if not download_url:
            logger.error("[步骤2] 未设置下载地址，无法执行下载")
            return self._stop_with_notice(0, "error", self.tr("Download failed"))
        logger.debug("[步骤2] 保存路径: %s", download_dir)

        logger.info("[步骤3] 开始下载更新包...")
        logger.debug("[步骤3] 下载地址: %s", download_url)
        self.download_attempts += 1
        downloaded_zip_path, download_error = self.download_file(
            download_url,
            download_dir,
            self.progress_signal,
            use_proxies=self.get_proxy_data(),
        )
        if not downloaded_zip_path:
            if download_error:
                logger.error("[步骤3] 下载失败: %s", download_error)
                return self._stop_with_notice(
                    0,
                    "error",
                    f"{self.tr('Download failed')}: {download_error}",
                )
            logger.error("[步骤3] 下载失败")
            return self._stop_with_notice(0, "error", self.tr("Download failed"))
        zip_file_path = downloaded_zip_path
        logger.debug("[步骤3] 下载文件: %s", zip_file_path)

        logger.info(
            "[步骤3] 下载完成，大小: %.2f MB",
            zip_file_path.stat().st_size / (1024 * 1024),
        )
        self._emit_info_bar("success", self.tr("Download complete"))

        mode_label = "hotfix" if hotfix else "full"

        self._write_update_metadata(
            download_dir,
            str(download_source),
            mode_label,
            str(self.latest_update_version or ""),
            self.download_attempts,
            zip_file_path.name,
        )

        logger.info("[步骤3] 准备重启以进行更新")
        self._mark_pending_release_version(
            str(self.latest_update_version or "")
        )
        return self._stop_with_notice(2)

    def _run_normal(self) -> None:
        """
        正常更新流程：检查更新、下载更新包并执行热更新/重启流程。
        """
        self.stop_flag = False
        deleted_backups: list[tuple[Path, Path]] = []
        # 资源目录热更新时使用的备份信息，用于异常时整体回滚
        resource_backup_dir: Path | None = None
        resource_backups: list[tuple[Path, Path]] = []
        download_dir: Path | None = None
        zip_file_path: Path | None = None

        try:
            if not self.service_coordinator:
                logger.error("service_coordinator 未初始化，无法执行更新")
                return self._stop_with_notice(0, "error", self.tr("Service is not ready, cannot check for updates"))

            # 步骤1: 检查更新
            logger.info("[步骤1] 开始检查更新...")
            self._emit_info_bar("info", self.tr("Checking for updates..."))
            update_info = self.check_update()

            download_url = (
                update_info.get("url") if isinstance(update_info, dict) else None
            )
            download_source = (
                update_info.get("source")
                if isinstance(update_info, dict)
                else "unknown"
            )

            hotfix = (
                update_info.get("update_type") == "incremental"
                if isinstance(update_info, dict)
                else None
            )

            if self.force_full_download and self.update_target == "resource":
                hotfix = False

            if not download_url:
                return self._stop_after_check_failure(update_info)

            logger.info("[步骤1] 检查完成: 发现新版本 %s", self.latest_update_version)
            logger.info("[步骤1] 下载来源: %s", download_source)
            logger.info("[步骤1] 下载地址: %s", str(download_url)[:100])

            # 步骤2: 检查是否支持热更新
            if self.force_full_download:
                logger.info(
                    "[步骤2] 强制下载模式，跳过 %s/%s/hotfix 检查",
                    CFA_SETTING_FILENAME,
                    LEGACY_UPDATE_FLAG_FILENAME,
                )
            elif download_source == "github" and self.update_target == "software":
                # 先使用检查阶段挑选到的增量包；未命中增量包时才走旧配置兼容逻辑。
                if hotfix:
                    logger.info("[步骤2] 已匹配到软件增量包，跳过热更新配置检查")
                else:
                    logger.info("[步骤2] 开始判断Github热更新支持...")
                    cfa_setting_url = self._form_github_url(
                        self.url, "cfa_setting", str(self.latest_update_version)
                    )
                    legacy_update_flag_url = self._form_github_url(
                        self.url, "update_flag", str(self.latest_update_version)
                    )
                    if not cfa_setting_url and not legacy_update_flag_url:
                        logger.info("[步骤2] 无法获取热更新配置 URL，继续使用已选择的更新包")
                    else:
                        logger.debug(
                            "[步骤2] %s URL: %s",
                            CFA_SETTING_FILENAME,
                            cfa_setting_url,
                        )
                        logger.debug(
                            "[步骤2] %s URL: %s",
                            LEGACY_UPDATE_FLAG_FILENAME,
                            legacy_update_flag_url,
                        )

                        # 获取更新标志位判断是否可以使用仓库 zipball 增量包。
                        hotfix = self.check_for_hotfix(
                            cfa_setting_url,
                            legacy_update_flag_url,
                        )
                        logger.info("[步骤2]热更新支持: %s", hotfix)
                        if hotfix and download_source == "github":
                            download_url = self._form_github_url(
                                self.url, "hotfix", str(self.latest_update_version)
                            )
                            logger.info("[步骤2] 热更新支持，更换下载地址: %s", download_url)

            self._emit_info_bar("info", self.tr("Preparing to download update..."))

            download_dir = Path.cwd() / "update" / "new_version"
            download_dir.mkdir(parents=True, exist_ok=True)
            if not download_url:
                logger.error("[步骤2] 未设置下载地址，无法执行下载")
                return self._stop_with_notice(0, "error", self.tr("Download failed"))
            logger.debug("[步骤2] 保存路径: %s", download_dir)

            logger.info("[步骤3] 开始下载更新包...")
            logger.debug("[步骤3] 下载地址: %s", download_url)
            self.download_attempts += 1
            downloaded_zip_path, download_error = self.download_file(
                download_url,
                download_dir,
                self.progress_signal,
                use_proxies=self.get_proxy_data(),
            )
            if not downloaded_zip_path:
                if download_error:
                    logger.error("[步骤3] 下载失败: %s", download_error)
                    return self._stop_with_notice(
                        0,
                        "error",
                        f"{self.tr('Download failed')}: {download_error}",
                    )
                logger.error("[步骤3] 下载失败")
                return self._stop_with_notice(0, "error", self.tr("Download failed"))
            zip_file_path = downloaded_zip_path
            logger.debug("[步骤3] 下载文件: %s", zip_file_path)

            logger.info(
                "[步骤3] 下载完成，大小: %.2f MB",
                zip_file_path.stat().st_size / (1024 * 1024),
            )
            self._emit_info_bar("success", self.tr("Download complete"))

            mode_label = "hotfix" if hotfix else "full"

            self._write_update_metadata(
                download_dir,
                str(download_source),
                mode_label,
                str(self.latest_update_version or ""),
                self.download_attempts,
                zip_file_path.name,
            )

            if self.update_target == "software":
                logger.info("[步骤3] 软件/UI 更新交由外部更新器执行，准备重启")
                self._mark_pending_release_version(
                    str(self.latest_update_version or "")
                )
                return self._stop_with_notice(2)

            if download_source == "mirror":
                logger.info("[步骤3] 准备重启以进行镜像更新")
                self._mark_pending_release_version(
                    str(self.latest_update_version or "")
                )
                return self._stop_with_notice(2)

            # 步骤3: 判断是否可以热更新
            if not hotfix:
                logger.info("[步骤3] 热更新标志位仍不匹配，转向补丁准备流程")
                return self._stop_with_notice(2)
            logger.info("[步骤4] 开始执行热更新，准备解压更新包...")
            self._emit_info_bar("info", self.tr("Applying hotfix..."))

            logger.debug("[步骤4] 解压更新包到 hotfix 目录")
            hotfix_dir = Path.cwd() / "hotfix"
            hotfix_root = self.extract_zip(zip_file_path, hotfix_dir)
            if not hotfix_root:
                logger.error("[步骤4] 解压更新包失败")
                self._cleanup_update_artifacts(download_dir, zip_file_path)
                return self._stop_with_notice(0, "error", self.tr("Failed to update"))
            logger.info("[步骤4] 更新包解压完成: %s", hotfix_root)
            payload_root = self._resolve_payload_root(hotfix_root)
            resource_package = self._is_resource_package(payload_root)
            logger.info(
                "[步骤4] 更新包类型判定: %s (payload=%s)",
                "资源更新" if resource_package else "应用更新",
                payload_root,
            )
            if not resource_package:
                logger.warning(
                    "[步骤4] 资源热更仅接受 image/index 包，当前包不是纯资源包，已取消应用"
                )
                self._cleanup_update_artifacts(download_dir, zip_file_path)
                return self._stop_with_notice(0, "error", self.tr("Failed to update"))

            # 获取 bundle 路径
            bundle_path = self._get_bundle_path()
            if not bundle_path:
                self._cleanup_update_artifacts(download_dir, zip_file_path)
                return self._stop_for_missing_bundle()
            bundle_path_obj = Path(bundle_path)
            logger.debug("[步骤4] Bundle 路径: %s", bundle_path_obj)

            logger.info("[步骤5] 使用安全覆盖模式进行热更新")
            project_path = bundle_path_obj
            if not hotfix_root or not hotfix_root.exists():
                logger.error("[步骤5] hotfix 目录不存在，无法覆盖")
                self._cleanup_update_artifacts(download_dir, zip_file_path)
                return self._stop_with_notice(0, "error", self.tr("Failed to update"))

            if resource_package:
                image_applied, image_skipped, index_applied, index_skipped = (
                    self._apply_resource_hotfix(payload_root, project_path)
                )
                logger.info(
                    "[步骤5][资源更新] 差异应用完成: image 应用 %s 跳过 %s, index 应用 %s 跳过 %s",
                    image_applied,
                    image_skipped,
                    index_applied,
                    index_skipped,
                )
                if self._sync_interface_resource_version(
                    bundle_path_obj,
                    self.latest_update_version,
                ):
                    logger.info("[步骤5][资源更新] interface 资源版本同步完毕")
                else:
                    logger.warning("[步骤5][资源更新] interface 资源版本同步失败，界面可能显示旧版本")
            # 步骤5: 完成
            logger.info("[步骤5] 热更新成功完成!")
            logger.info("=" * 50)
            self._emit_info_bar("success", self.tr("Update applied successfully"))
            self._cleanup_update_artifacts(download_dir, zip_file_path)
            # 触发服务协调器重新初始化
            signalBus.fs_reinit_requested.emit()
            self.stop_signal.emit(1)

        except Exception as e:
            # 资源目录异常回滚
            if resource_backups:
                logger.warning("[步骤5] 更新失败，正在恢复资源备份目录...")
                for original_path, backup_path in reversed(resource_backups):
                    try:
                        if not backup_path.exists():
                            continue
                        # 清理已被部分覆盖/删除的原目录
                        if original_path.exists():
                            if original_path.is_file():
                                original_path.unlink()
                            else:
                                shutil.rmtree(original_path)
                        # 使用备份进行还原
                        if backup_path.is_dir():
                            shutil.copytree(backup_path, original_path)
                        else:
                            original_path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(backup_path, original_path)
                        logger.debug("[步骤5] 已恢复资源目录: %s", original_path)
                    except Exception as restore_err:
                        logger.exception(
                            "[步骤5] 恢复资源目录失败: %s -> %s",
                            original_path,
                            restore_err,
                        )
                resource_backups.clear()

            if deleted_backups:
                logger.warning("[步骤5] 更新失败，正在恢复已删除文件...")
                for original_path, backup_path in reversed(deleted_backups):
                    try:
                        if backup_path.exists():
                            original_path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(backup_path, original_path)
                            logger.debug("[步骤5] 已恢复文件: %s", original_path)
                    except Exception as restore_err:
                        logger.exception(
                            "[步骤5] 恢复文件失败: %s -> %s",
                            original_path,
                            restore_err,
                        )
                deleted_backups.clear()
            logger.exception("更新过程中出现错误: %s", e)
            if download_dir is not None and zip_file_path is not None:
                self._cleanup_update_artifacts(download_dir, zip_file_path)
            self._stop_with_notice(0, "error", self.tr("Failed to update"))
        finally:
            # 清理资源备份目录
            if resource_backup_dir and resource_backup_dir.exists():
                try:
                    shutil.rmtree(resource_backup_dir)
                except Exception as cleanup_err:
                    logger.debug("[步骤5] 清理资源备份目录失败: %s", cleanup_err)

    def check_update(self, fetch_download_url: bool = True) -> dict | bool:
        # 防止外部直接调用 check_update 时上下文未初始化
        self._init_run_context()
        self._begin_check_state()
        logger.info("  [检查更新] 开始检查...")
        logger.debug(
            "  [检查更新] 资源ID: %s, CDK: %s",
            self.current_res_id,
            "***" if self.mirror_cdk else "无",
        )
        # 记录本次检查的关键开关状态，便于排查“为何走 GitHub / Mirror / 强制下载模式”
        try:
            force_github_flag = cfg.get(cfg.force_github)
        except Exception:
            force_github_flag = None
        logger.debug(
            "  [检查更新] 开关状态: force_full_download=%s, force_github=%s",
            self.force_full_download,
            force_github_flag,
        )

        self.download_url = None
        self.version_name = None
        self.release_note = ""

        mirror_request_version = (
            self.FORCE_FULL_DOWNLOAD_VERSION
            if self.force_full_download
            else self.current_version
        )

        # 尝试 Mirror 源；强制全量下载时使用约定版本号请求完整资源包
        if self.current_res_id:
            if self.force_full_download:
                logger.info(
                    "  [检查更新] 强制全量下载模式：使用 MirrorChyan 请求全量包，current_version=%s",
                    mirror_request_version,
                )
            else:
                logger.info("  [检查更新] 尝试 MirrorChyan 源...")
            mirror_result = self.mirror_check(
                res_id=self.current_res_id,
                cdk=self.mirror_cdk,
                version=mirror_request_version,
                channel=self.current_channel,
                os_type=self.current_os_type,
                arch=self.current_arch,
            )

            mirror_status = mirror_result.get("status")
            mirror_data = mirror_result.get("data", {})
            mirror_url = mirror_data.get("url")
            mirror_version = mirror_data.get("version_name")
            self.release_note = mirror_data.get("release_note", "")
            logger.debug("  [检查更新] Mirror 返回状态: %s", mirror_result.get("msg"))

            # Mirror 检查表示当前版本已是最新
            if mirror_status == "no_need":
                if self.force_full_download:
                    logger.info(
                        "  [检查更新] Mirror 在强制全量下载模式下返回 no_need，回退 GitHub 最新版本"
                    )
                else:
                    logger.info("  [检查更新] Mirror: 当前已是最新版本")
                    self.latest_update_version = self.current_version
                    self._save_latest_update_version(self.latest_update_version)
                    self._mark_check_no_update()
                    return False
            elif mirror_status == "failed_info":
                logger.info(
                    "  [检查更新] Mirror 检查失败: %s", mirror_result.get("msg")
                )

            # 记录 Mirror 返回的版本，用于后续逻辑或 GitHub 回退
            if mirror_version:
                self.version_name = mirror_version
                self.latest_update_version = mirror_version
                self._save_latest_update_version(self.latest_update_version)
                if not fetch_download_url:
                    # 只需要版本信息就提前返回
                    self._emit_info_bar(
                        "info",
                        self.tr("Found update: ") + str(self.latest_update_version),
                    )
                    result_data = {
                        "source": "mirror",
                        "version": self.latest_update_version,
                        "update_type": mirror_data.get("update_type"),
                    }
                    if self.release_note:
                        result_data["release_note"] = self.release_note
                    if mirror_url:
                        result_data["url"] = mirror_url
                    return result_data

                # 下载模式下，Mirror 有直链则直接返回，否则继续 GitHub 获取下载
                if isinstance(mirror_url, str) and mirror_url:
                    logger.info("  [检查更新] Mirror: 找到新版本 %s", mirror_version)
                    logger.debug(
                        "  [检查更新] Mirror 下载地址: %s",
                        mirror_url[:80] if mirror_url else "N/A",
                    )
                    self.download_url = mirror_url
                    self._emit_info_bar(
                        "info",
                        self.tr("Found update: ") + str(self.latest_update_version),
                    )
                    return {
                        "url": mirror_url,
                        "update_type": mirror_data.get("update_type"),
                        "source": "mirror",
                        "version": self.latest_update_version,
                    }
                else:
                    logger.info(
                        "  [检查更新] Mirror 返回版本 %s 但无下载地址，回退 GitHub 获取包",
                        mirror_version,
                    )
            else:
                logger.info("  [检查更新] Mirror 未提供版本号，回退 GitHub 检查")
        else:
            # 进入该分支的两种典型情况：
            # 1) current_res_id 为空：当前资源未配置 MirrorChyan ID
            if not self.current_res_id:
                logger.info(
                    "  [检查更新] 因未配置 MirrorChyan 资源ID，直接跳过 Mirror 源"
                )
            logger.info(
                "  [检查更新] 回退到 GitHub 最新版本检查"
            )

        # 尝试 GitHub
        logger.info("  [检查更新] 切换到 GitHub 源...")
        if not self.url:
            logger.warning("  [检查更新] GitHub: 未配置项目地址")
            self._record_check_error(self.tr("GitHub update check failed"))
            return False

        if self.version_name and not self.force_full_download:
            github_api_url = self._form_github_url(
                self.url, "download", self.version_name, channel=self.current_channel
            )
        else:
            github_api_url = self._form_github_url(self.url, "download", channel=self.current_channel)
        if not github_api_url:
            logger.warning("  [检查更新] GitHub: API 地址解析失败")
            self._record_check_error(self.tr("GitHub update check failed"))
            return False

        logger.debug("  [检查更新] GitHub API: %s", github_api_url)

        # 调用 GitHub 接口查询最新 release
        github_result = self.github_check(
            github_api_url,
            version="" if self.force_full_download else self.current_version,
            channel=self.current_channel,
        )

        if not isinstance(github_result, dict):
            self._record_check_error(self.tr("GitHub update check failed"))
            return False

        if github_result.get("status"):
            status = github_result.get("status")
            logger.info("  [检查更新] GitHub 返回状态: %s", status)
            if status == "failed":
                raw_msg = github_result.get("msg")
                msg = (
                    str(raw_msg)
                    if raw_msg is not None
                    else self.tr("GitHub update check failed")
                )
                self._record_check_error(msg)
                return False
            if status == "no_need" and not self.force_full_download:
                logger.info("  [检查更新] GitHub: 当前已是最新版本")
                self.latest_update_version = self.current_version
                self._save_latest_update_version(self.latest_update_version)
                self._mark_check_no_update()
                return False

        tag_name = github_result.get("tag_name") or github_result.get("name")
        target_version = str(
            tag_name or self.latest_update_version or self.current_version
        )
        body = github_result.get("body", "")
        self.release_note = str(body) if body is not None else ""

        if not fetch_download_url:
            self.latest_update_version = str(target_version)
            self._save_latest_update_version(self.latest_update_version)
            self._emit_info_bar(
                "info", self.tr("Found update: ") + str(self.latest_update_version)
            )
            result_data = {
                "source": "github",
                "version": self.latest_update_version,
            }
            if self.release_note:
                result_data["release_note"] = self.release_note
            return result_data

        update_type = "full"
        if self.update_target == "resource":
            download_asset, update_type = self._select_resource_github_asset(
                github_result.get("assets", []) or [],
                target_version,
                prefer_incremental=not self.force_full_download,
                full_only=(self.force_full_download and self.update_target == "resource"),
            )
        elif self.update_target == "software":
            download_asset, update_type = self._select_software_github_asset(
                github_result.get("assets", []) or [],
                target_version,
            )
        else:
            download_asset = self._select_github_asset_by_keywords(
                github_result.get("assets", []) or [], target_version
            )
        if not download_asset:
            logger.warning("  [检查更新] GitHub: 未找到下载地址")
            self._record_check_error(self.tr("GitHub update check failed"))
            return False

        download_url = download_asset.get("browser_download_url")

        if not download_url:
            logger.warning("  [检查更新] GitHub: 未找到下载地址")
            self._record_check_error(self.tr("GitHub update check failed"))
            return False
        logger.info("  [检查更新] GitHub: 找到新版本 %s", tag_name)
        logger.debug(
            "  [检查更新] GitHub 下载地址: %s",
            download_url[:80] if download_url else "N/A",
        )
        self.download_url = download_url
        self.latest_update_version = str(target_version)
        self._save_latest_update_version(self.latest_update_version)
        self._emit_info_bar(
            "info", self.tr("Found update: ") + str(self.latest_update_version)
        )
        result_data = {
            "url": download_url,
            "source": "github",
            "version": self.latest_update_version,
            "update_type": update_type,
        }
        if self.release_note:
            result_data["release_note"] = self.release_note
        return result_data

    def _select_github_asset_by_keywords(
        self,
        assets: Any,
        target_version: str,
        primary_name: str | None = None,
    ) -> dict | None:
        """
        在 GitHub release 资产中使用项目名、版本、OS、架构和压缩后缀组合匹配命中率最高的文件。
        """
        normalized_tokens = []
        for part in (
            primary_name or self.project_name,
            target_version,
            self.current_os_type,
            self.current_arch,
        ):
            if isinstance(part, str) and part:
                normalized_tokens.append(part.lower())

        version = str(target_version or "")
        stripped_version = version.lstrip("vV")
        if stripped_version and stripped_version != version:
            normalized_tokens.append(stripped_version.lower())

        normalized_assets = assets if isinstance(assets, list) else []
        best_asset = None
        best_score = -1
        for asset in normalized_assets:
            if not isinstance(asset, dict):
                continue
            asset_name = asset.get("name")
            if not isinstance(asset_name, str):
                continue
            normalized_name = asset_name.lower()
            if normalized_name.endswith((".zip", ".tar.gz", ".tgz")):
                pass
            else:
                continue

            score = sum(1 for token in normalized_tokens if token in normalized_name)
            if (
                best_asset is None
                or score > best_score
                or (
                    score == best_score
                    and len(normalized_name) < len(best_asset.get("name", "") or "")
                )
            ):
                best_asset = asset
                best_score = int(score)

        return best_asset

    def _select_resource_github_asset(
        self,
        assets: Any,
        target_version: str,
        *,
        prefer_incremental: bool,
        full_only: bool = False,
    ) -> tuple[dict | None, str]:
        """为资源更新选择 GitHub 资产（高层增量：hotfix 优先，全量兜底）。"""
        normalized_assets = assets if isinstance(assets, list) else []
        version = str(target_version or "").lower()
        stripped_version = version.lstrip("v")
        incremental_keywords = ("hotfix", "incremental", "patch")

        def _is_archive(name: str) -> bool:
            lowered = name.lower()
            return lowered.endswith((".zip", ".tar.gz", ".tgz"))

        def _version_score(name: str) -> int:
            lowered = name.lower()
            score = 0
            if version and version in lowered:
                score += 2
            if stripped_version and stripped_version in lowered:
                score += 1
            return score

        incremental_candidates: list[dict] = []
        full_candidates: list[dict] = []

        for asset in normalized_assets:
            if not isinstance(asset, dict):
                continue
            asset_name = asset.get("name")
            if not isinstance(asset_name, str) or not _is_archive(asset_name):
                continue
            lowered = asset_name.lower()
            if any(keyword in lowered for keyword in incremental_keywords):
                incremental_candidates.append(asset)
            else:
                full_candidates.append(asset)

        def _pick_best(candidates: list[dict]) -> dict | None:
            if not candidates:
                return None
            return sorted(
                candidates,
                key=lambda item: (
                    -_version_score(str(item.get("name", ""))),
                    len(str(item.get("name", ""))),
                ),
            )[0]

        incremental_best = _pick_best(incremental_candidates)
        full_best = _pick_best(full_candidates)

        if full_only:
            if full_best:
                return full_best, "full"
            return None, "full"

        if prefer_incremental and incremental_best:
            return incremental_best, "incremental"
        if full_best:
            return full_best, "full"
        if incremental_best:
            return incremental_best, "incremental"
        return None, "full"

    def _select_software_github_asset(
        self,
        assets: Any,
        target_version: str,
    ) -> tuple[dict | None, str]:
        """
        为软件更新优先选择增量包（incremental/hotfix/patch），未命中则回退全量包。
        """
        normalized_assets = assets if isinstance(assets, list) else []
        incremental_keywords = ("incremental", "hotfix", "patch")

        tokens = [
            str(self.project_name or "").lower(),
            str(self.current_os_type or "").lower(),
            str(self.current_arch or "").lower(),
            str(target_version or "").lower(),
            str(target_version or "").lstrip("vV").lower(),
        ]
        tokens = [token for token in tokens if token]

        def _is_archive(name: str) -> bool:
            lowered = name.lower()
            return lowered.endswith((".zip", ".tar.gz", ".tgz"))

        def _score(name: str) -> int:
            lowered = name.lower()
            return sum(1 for token in tokens if token in lowered)

        incremental_candidates: list[dict] = []
        full_candidates: list[dict] = []

        for asset in normalized_assets:
            if not isinstance(asset, dict):
                continue
            asset_name = asset.get("name")
            if not isinstance(asset_name, str) or not _is_archive(asset_name):
                continue

            lowered = asset_name.lower()
            if any(keyword in lowered for keyword in incremental_keywords):
                incremental_candidates.append(asset)
            else:
                full_candidates.append(asset)

        def _pick_best(candidates: list[dict]) -> dict | None:
            if not candidates:
                return None
            return sorted(
                candidates,
                key=lambda item: (
                    -_score(str(item.get("name", ""))),
                    len(str(item.get("name", ""))),
                ),
            )[0]

        incremental_best = _pick_best(incremental_candidates)
        full_best = _pick_best(full_candidates)

        if incremental_best:
            return incremental_best, "incremental"
        if full_best:
            return full_best, "full"
        return None, "full"

    def check_ui_update(self, fetch_download_url: bool = True) -> dict | bool:
        """
        检查 UI 更新：
        - 资源 ID 固定为 UI 程序自身（MFW-PyQt6）
        - 版本号固定使用应用的 __version__
        - 逻辑整体与 check_update 保持一致（Mirror 优先，其次 GitHub）
        """
        # 保证运行环境（os_type / arch / current_version 等）已初始化（UI 模式）
        self._init_run_context(ui_mode=True)
        self._begin_check_state()

        logger.info("  [检查更新-UI] 开始检查 UI 更新...")
        from app.common.__version__ import __version__

        mirror_id = "MFW-PyQt6"
        fixed_version = __version__
        url = "https://github.com/overflow65537/MFW-PyQt6"
        ui_name = "MFW-PyQt6"
        self.release_note = ""

        # 将当前版本也同步为固定版本，避免与多资源上下文的版本不一致
        self.current_version = fixed_version

        logger.debug(
            "  [检查更新-UI] 资源ID: %s, CDK: %s",
            mirror_id,
            "***" if self.mirror_cdk else "无",
        )

        # 记录 UI 更新检查的关键开关状态
        try:
            force_github_flag = cfg.get(cfg.force_github)
        except Exception:
            force_github_flag = None
        logger.debug(
            "  [检查更新-UI] 开关状态: force_full_download=%s, force_github=%s",
            self.force_full_download,
            force_github_flag,
        )

        # 尝试 Mirror 源（强制下载模式跳过）
        if not self.force_full_download:
            logger.info("  [检查更新] 尝试 MirrorChyan 源...")
            mirror_result = self.mirror_check(
                res_id=mirror_id,
                cdk=self.mirror_cdk,
                version=fixed_version,
                channel="stable",
                os_type=self.current_os_type,
                arch=self.current_arch,
            )

            mirror_status = mirror_result.get("status")
            mirror_data = mirror_result.get("data", {})
            mirror_url = mirror_data.get("url")
            mirror_version = mirror_data.get("version_name")
            self.release_note = mirror_data.get("release_note", "")
            logger.debug("  [检查更新] Mirror 返回状态: %s", mirror_result.get("msg"))

            # Mirror 检查表示当前版本已是最新
            if mirror_status == "no_need":
                logger.info("  [检查更新] Mirror: 当前已是最新版本")
                self.latest_update_version = self.current_version
                self._save_latest_update_version(self.latest_update_version)
                self._mark_check_no_update()
                return False
            elif mirror_status == "failed_info":
                logger.info(
                    "  [检查更新] Mirror 检查失败: %s", mirror_result.get("msg")
                )

            # 记录 Mirror 返回的版本，用于后续逻辑或 GitHub 回退
            if mirror_version:
                self.version_name = mirror_version
                self.latest_update_version = mirror_version
                self._save_latest_update_version(self.latest_update_version)
                if not fetch_download_url:
                    # 只需要版本信息就提前返回
                    self._emit_info_bar(
                        "info",
                        self.tr("Found update: ") + str(self.latest_update_version),
                    )
                    result_data = {
                        "source": "mirror",
                        "version": self.latest_update_version,
                        "update_type": mirror_data.get("update_type"),
                    }
                    if self.release_note:
                        result_data["release_note"] = self.release_note
                    if mirror_url:
                        result_data["url"] = mirror_url
                    return result_data

                # 下载模式下，Mirror 有直链则直接返回，否则继续 GitHub 获取下载
                if isinstance(mirror_url, str) and mirror_url:
                    logger.info("  [检查更新] Mirror: 找到新版本 %s", mirror_version)
                    logger.debug(
                        "  [检查更新] Mirror 下载地址: %s",
                        mirror_url[:80] if mirror_url else "N/A",
                    )
                    self.download_url = mirror_url
                    self._emit_info_bar(
                        "info",
                        self.tr("Found update: ") + str(self.latest_update_version),
                    )
                    return {
                        "url": mirror_url,
                        "source": "mirror",
                        "version": self.latest_update_version,
                    }
                else:
                    logger.info(
                        "  [检查更新] Mirror 返回版本 %s 但无下载地址，回退 GitHub 获取包",
                        mirror_version,
                    )
            else:
                logger.info("  [检查更新] Mirror 未提供版本号，回退 GitHub 检查")
        else:
            logger.info(
                "  [检查更新] 强制下载模式：跳过 Mirror 源，直接使用 GitHub 最新版本"
            )

        # 尝试 GitHub
        logger.info("  [检查更新] 切换到 GitHub 源...")
        if not url:
            logger.warning("  [检查更新] GitHub: 未配置项目地址")
            self._record_check_error(self.tr("GitHub update check failed"))
            return False

        if self.version_name and not self.force_full_download:
            github_api_url = self._form_github_url(url, "download", self.version_name, channel=self.current_channel)
        else:
            github_api_url = self._form_github_url(url, "download", channel=self.current_channel)
        if not github_api_url:
            logger.warning("  [检查更新] GitHub: API 地址解析失败")
            self._record_check_error(self.tr("GitHub update check failed"))
            return False

        logger.debug("  [检查更新] GitHub API: %s", github_api_url)

        # 调用 GitHub 接口查询最新 release
        github_result = self.github_check(
            github_api_url,
            version="" if self.force_full_download else fixed_version,
            channel=self.current_channel,
        )

        if not isinstance(github_result, dict):
            self._record_check_error(self.tr("GitHub update check failed"))
            return False

        if github_result.get("status"):
            status = github_result.get("status")
            logger.info("  [检查更新] GitHub 返回状态: %s", status)
            if status == "failed":
                raw_msg = github_result.get("msg")
                msg = (
                    str(raw_msg)
                    if raw_msg is not None
                    else self.tr("GitHub update check failed")
                )
                self._record_check_error(msg)
                return False
            if status == "no_need" and not self.force_full_download:
                logger.info("  [检查更新] GitHub: 当前已是最新版本")
                self.latest_update_version = self.current_version
                self._save_latest_update_version(self.latest_update_version)
                self._mark_check_no_update()
                return False

        tag_name = github_result.get("tag_name") or github_result.get("name")
        target_version = str(
            tag_name or self.latest_update_version or self.current_version
        )
        body = github_result.get("body", "")
        self.release_note = str(body) if body is not None else ""

        if not fetch_download_url:
            self.latest_update_version = str(target_version)
            self._save_latest_update_version(self.latest_update_version)
            self._emit_info_bar(
                "info", self.tr("Found update: ") + str(self.latest_update_version)
            )
            result_data = {
                "source": "github",
                "version": self.latest_update_version,
            }
            if self.release_note:
                result_data["release_note"] = self.release_note
            return result_data

        download_asset = self._select_github_asset_by_keywords(
            github_result.get("assets", []) or [],
            target_version,
            primary_name=ui_name,
        )
        if not download_asset:
            logger.warning("  [检查更新] GitHub: 未找到下载地址")
            self._record_check_error(self.tr("GitHub update check failed"))
            return False

        download_url = download_asset.get("browser_download_url")

        if not download_url:
            logger.warning("  [检查更新] GitHub: 未找到下载地址")
            self._record_check_error(self.tr("GitHub update check failed"))
            return False
        logger.info("  [检查更新] GitHub: 找到新版本 %s", tag_name)
        logger.debug(
            "  [检查更新] GitHub 下载地址: %s",
            download_url[:80] if download_url else "N/A",
        )
        self.download_url = download_url
        self.latest_update_version = str(target_version)
        self._save_latest_update_version(self.latest_update_version)
        self._emit_info_bar(
            "info", self.tr("Found update: ") + str(self.latest_update_version)
        )
        result_data = {
            "url": download_url,
            "source": "github",
            "version": self.latest_update_version,
        }
        if self.release_note:
            result_data["release_note"] = self.release_note
        return result_data

    def stop(self):
        self.stop_flag = True
        self.stop_signal.emit(0)

    def _emit_info_bar(self, level: str, message: str | None):
        """向主界面请求显示 InfoBar 提示"""
        # 在仅检查模式下不打扰用户界面，避免弹出 InfoBar 提示
        if self.check_only or self.suppress_info_bar:
            return
        if message:
            self.info_bar_signal.emit(level or "info", message)

    def _stop_with_notice(
        self, code: int, level: str | None = None, message: str | None = None
    ) -> None:
        """统一处理终止信号和可选的 InfoBar 通知。"""
        if level == "error":
            self._record_check_error(message)
        if level and message:
            self._emit_info_bar(level, message)
        self.stop_signal.emit(code)

    def _form_github_url(
        self, url: str, mode: str, version: str | None = None, channel: str = "stable"
    ) -> str | None:
        """根据给定的URL和模式返回相应的链接。

        Args:
            url (str): GitHub项目的URL。
            mode (str): 模式（"issue"、"download"、"about"、"cfa_setting"或"update_flag"）。
            version (str | None): 指定版本，仅在 cfa_setting / update_flag 模式下使用。
            channel (str): 更新频道（"stable"/"beta"/"alpha"），影响 releases 端点选择。

        Returns:
            str | None: 对应的链接。
        """
        parts = url.split("/")
        try:
            username = parts[3]
            repository = parts[4]
        except IndexError:
            return None
        return_url = None
        if mode == "issue":
            return_url = f"https://github.com/{username}/{repository}/issues"
        elif mode == "download":
            if version:
                return_url = f"https://api.github.com/repos/{username}/{repository}/releases/tags/{version}"
            elif channel in ("alpha", "beta"):
                # GitHub /releases/latest 会跳过 prerelease，alpha/beta 频道改用列表端点
                return_url = f"https://api.github.com/repos/{username}/{repository}/releases?per_page=20"
            else:
                return_url = f"https://api.github.com/repos/{username}/{repository}/releases/latest"
        elif mode == "about":
            return_url = f"https://github.com/{username}/{repository}"
        elif mode == "cfa_setting":
            if not version:
                return None
            return_url = f"https://raw.githubusercontent.com/{username}/{repository}/{version}/{CFA_SETTING_FILENAME}"
        elif mode == "update_flag":
            if not version:
                return None
            return_url = f"https://raw.githubusercontent.com/{username}/{repository}/{version}/{LEGACY_UPDATE_FLAG_FILENAME}"
        elif mode == "hotfix":
            if not version:
                return None
            return_url = f"https://api.github.com/repos/{username}/{repository}/zipball/{version}"
        return return_url


class MultiResourceUpdate(Update):
    """
    多资源更新子类，专门用于处理 bundle 的多资源更新。
    继承自 Update 类，重写 run 方法以使用多资源更新流程。
    """

    def _get_bundle_path(self) -> str | None:
        """根据 interface 中的 name 获取对应的 bundle 路径"""
        if not self.service_coordinator:
            logger.error("service_coordinator 未初始化")
            return None

        # 从 interface 中获取 bundle 名称
        bundle_name = self.interface.get("name", "")
        if not bundle_name:
            logger.error("interface 中未找到 bundle 名称")
            return None

        try:
            # 根据 bundle 名称获取 bundle 信息
            bundle_info = self.service_coordinator.config_service.get_bundle(
                bundle_name
            )
            bundle_path = bundle_info.get("path", "")

            if not bundle_path:
                logger.error(f"Bundle '{bundle_name}' 没有路径信息")
                return None

            # 处理相对路径
            bundle_path_obj = Path(bundle_path)
            if not bundle_path_obj.is_absolute():
                bundle_path_obj = Path.cwd() / bundle_path_obj

            logger.debug(f"获取到 bundle '{bundle_name}' 的路径: {bundle_path_obj}")
            return str(bundle_path_obj)
        except FileNotFoundError as e:
            logger.warning(f"Bundle '{bundle_name}' 不存在: {e}")
            return None
        except Exception as e:
            logger.error(f"获取 bundle '{bundle_name}' 路径失败: {e}")
            return None

    def run(self):
        """
        线程入口，使用多资源更新流程。
        """
        # 防止多次重复运行（包括误调用 run 或多次 start）
        if self._is_running:
            logger.warning("检测到更新线程重复运行请求，本次调用将被忽略")
            return

        self._is_running = True
        try:
            # 每次运行前按当前配置初始化上下文（包括 interface / 频道 / 版本 等）
            self._init_run_context()
            if self.check_only:
                logger.info("以仅检查模式运行更新器（check_only=True）")
                self._run_check_only()
            else:
                logger.info("以多资源适配模式运行更新器")
                self._run_multi_resource_update()
        finally:
            self._is_running = False

    def _run_multi_resource_update(self) -> None:
        """
        多资源适配模式更新流程：检查更新、下载更新包并执行热更新流程。
        """
        self.stop_flag = False

        deleted_backups: list[tuple[Path, Path]] = []
        # 资源目录热更新时使用的备份信息，用于异常时整体回滚
        resource_backup_dir: Path | None = None
        resource_backups: list[tuple[Path, Path]] = []
        download_dir: Path | None = None
        zip_file_path: Path | None = None

        try:
            if not self.service_coordinator:
                logger.error("service_coordinator 未初始化，无法执行更新")
                return self._stop_with_notice(0, "error", self.tr("Service is not ready, cannot check for updates"))

            # 步骤1: 检查更新
            logger.info("[步骤1] 开始检查更新...")
            self._emit_info_bar("info", self.tr("Checking for updates..."))
            update_info = self.check_update()

            download_url = (
                update_info.get("url") if isinstance(update_info, dict) else None
            )
            download_source = (
                update_info.get("source")
                if isinstance(update_info, dict)
                else "unknown"
            )
            if download_source == "github" and not self.interface.get(
                "mirrorchyan_multiplatform", False
            ):
                download_url = self._form_github_url(
                    self.url, "hotfix", str(self.latest_update_version)
                )

            if not download_url:
                return self._stop_after_check_failure(update_info)

            logger.info("[步骤1] 检查完成: 发现新版本 %s", self.latest_update_version)
            logger.info("[步骤1] 下载来源: %s", download_source)
            logger.info("[步骤1] 下载地址: %s", str(download_url)[:100])

            self._emit_info_bar("info", self.tr("Preparing to download update..."))

            download_dir = Path.cwd() / "update" / "new_version"
            download_dir.mkdir(parents=True, exist_ok=True)
            if not download_url:
                logger.error("[步骤2] 未设置下载地址，无法执行下载")
                return self._stop_with_notice(0, "error", self.tr("Download failed"))
            logger.debug("[步骤2] 保存路径: %s", download_dir)

            logger.info("[步骤3] 开始下载更新包...")
            logger.debug("[步骤3] 下载地址: %s", download_url)
            self.download_attempts += 1
            downloaded_zip_path, download_error = self.download_file(
                download_url,
                download_dir,
                self.progress_signal,
                use_proxies=self.get_proxy_data(),
            )
            if not downloaded_zip_path:
                if download_error:
                    logger.error("[步骤3] 下载失败: %s", download_error)
                    return self._stop_with_notice(
                        0,
                        "error",
                        f"{self.tr('Download failed')}: {download_error}",
                    )
                logger.error("[步骤3] 下载失败")
                return self._stop_with_notice(0, "error", self.tr("Download failed"))
            zip_file_path = downloaded_zip_path
            logger.debug("[步骤3] 下载文件: %s", zip_file_path)

            logger.info(
                "[步骤3] 下载完成，大小: %.2f MB",
                zip_file_path.stat().st_size / (1024 * 1024),
            )
            self._emit_info_bar("success", self.tr("Download complete"))

            logger.info("[步骤4] 开始执行热更新，准备解压更新包...")
            self._emit_info_bar("info", self.tr("Applying hotfix..."))

            logger.debug("[步骤4] 解压更新包到 hotfix 目录")
            hotfix_dir = Path.cwd() / "hotfix"
            hotfix_root = self.extract_zip(zip_file_path, hotfix_dir)
            if not hotfix_root:
                logger.error("[步骤4] 解压更新包失败")
                self._cleanup_update_artifacts(download_dir, zip_file_path)
                return self._stop_with_notice(0, "error", self.tr("Failed to update"))
            logger.info("[步骤4] 更新包解压完成: %s", hotfix_root)
            payload_root = self._resolve_payload_root(hotfix_root)
            resource_package = self._is_resource_package(payload_root)
            logger.info(
                "[步骤4] 更新包类型判定: %s (payload=%s)",
                "资源更新" if resource_package else "应用更新",
                payload_root,
            )
            if not resource_package:
                logger.warning(
                    "[步骤4] 多资源热更仅接受 image/index 包，当前包不是纯资源包，已取消应用"
                )
                self._cleanup_update_artifacts(download_dir, zip_file_path)
                return self._stop_with_notice(0, "error", self.tr("Failed to update"))

            # 获取 bundle 路径
            bundle_path = self._get_bundle_path()
            if not bundle_path:
                self._cleanup_update_artifacts(download_dir, zip_file_path)
                return self._stop_for_missing_bundle()
            bundle_path_obj = Path(bundle_path)
            logger.debug("[步骤4] Bundle 路径: %s", bundle_path_obj)

            logger.info("[步骤5] 使用安全覆盖模式进行热更新")

            project_path = bundle_path_obj
            if not hotfix_root or not hotfix_root.exists():
                logger.error("[步骤5] hotfix 目录不存在，无法覆盖")
                self._cleanup_update_artifacts(download_dir, zip_file_path)
                return self._stop_with_notice(0, "error", self.tr("Failed to update"))

            if resource_package:
                image_applied, image_skipped, index_applied, index_skipped = (
                    self._apply_resource_hotfix(payload_root, project_path)
                )
                logger.info(
                    "[步骤5][资源更新] 差异应用完成: image 应用 %s 跳过 %s, index 应用 %s 跳过 %s",
                    image_applied,
                    image_skipped,
                    index_applied,
                    index_skipped,
                )
                if self._sync_interface_resource_version(
                    bundle_path_obj,
                    self.latest_update_version,
                ):
                    logger.info("[步骤5][资源更新] interface 资源版本同步完毕")
                else:
                    logger.warning("[步骤5][资源更新] interface 资源版本同步失败，界面可能显示旧版本")

            # 步骤5: 完成
            logger.info("[步骤5] 热更新成功完成!")
            logger.info("=" * 50)
            self._emit_info_bar("success", self.tr("Update applied successfully"))
            self._cleanup_update_artifacts(download_dir, zip_file_path)
            # 触发服务协调器重新初始化
            signalBus.fs_reinit_requested.emit()
            self.stop_signal.emit(1)

        except Exception as e:
            # 资源目录异常回滚
            if resource_backups:
                logger.warning("[步骤5] 更新失败，正在恢复资源备份目录...")
                for original_path, backup_path in reversed(resource_backups):
                    try:
                        if not backup_path.exists():
                            continue
                        # 清理已被部分覆盖/删除的原目录
                        if original_path.exists():
                            if original_path.is_file():
                                original_path.unlink()
                            else:
                                shutil.rmtree(original_path)
                        # 使用备份进行还原
                        if backup_path.is_dir():
                            shutil.copytree(backup_path, original_path)
                        else:
                            original_path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(backup_path, original_path)
                        logger.debug("[步骤5] 已恢复资源目录: %s", original_path)
                    except Exception as restore_err:
                        logger.exception(
                            "[步骤5] 恢复资源目录失败: %s -> %s",
                            original_path,
                            restore_err,
                        )
                resource_backups.clear()

            if deleted_backups:
                logger.warning("[步骤5] 更新失败，正在恢复已删除文件...")
                for original_path, backup_path in reversed(deleted_backups):
                    try:
                        if backup_path.exists():
                            original_path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(backup_path, original_path)
                            logger.debug("[步骤5] 已恢复文件: %s", original_path)
                    except Exception as restore_err:
                        logger.exception(
                            "[步骤5] 恢复文件失败: %s -> %s",
                            original_path,
                            restore_err,
                        )
                deleted_backups.clear()
            logger.exception("更新过程中出现错误: %s", e)
            if download_dir is not None and zip_file_path is not None:
                self._cleanup_update_artifacts(download_dir, zip_file_path)
            self._stop_with_notice(0, "error", self.tr("Failed to update"))
        finally:
            # 清理资源备份目录
            if resource_backup_dir and resource_backup_dir.exists():
                try:
                    shutil.rmtree(resource_backup_dir)
                except Exception as cleanup_err:
                    logger.debug("[步骤5] 清理资源备份目录失败: %s", cleanup_err)
