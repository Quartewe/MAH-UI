"""Single-file MAH battle-config editor plugin.

Read resource indexes, edit team and initial positions, and archive existing
battle actions while using official auto battle. Only an explicit save writes
a configuration; explicit rename moves its file. Can also run
with Python + PySide6 for a standalone preview.
"""
from __future__ import annotations

import copy as _doc_copy
import json as _doc_json
import math as _doc_math
import os as _doc_os
from pathlib import Path as _DocPath
import tempfile as _doc_tempfile


class ValidationError(ValueError):
    def __init__(self, errors):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("\n".join(self.errors))


def _doc_integer(value):
    return (isinstance(value, int) and not isinstance(value, bool)) or (
        isinstance(value, float) and _doc_math.isfinite(value) and value.is_integer())


def _doc_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"JSON 中存在重复字段：{key}")
        result[key] = value
    return result


def _doc_role(key):
    return key in ("LEADER", "SUPPORT", "2", "3", "4", "5", "6")


def default_initial_positions(columns, rows):
    """Return verified 2026 opening cells; custom board sizes have no preset."""
    if type(columns) is not int or type(rows) is not int or rows < 2:
        return None
    if columns == 3:
        left, right = 0, 2
    elif columns == 5:
        left, right = 1, 3
    else:
        return None
    return {1: (left, 0), 2: (right, 0), 3: (left, 1), 4: (right, 1)}


_doc_new_sentinel = object()


class ConfigDocument:
    """Edit six team slots; board data and archived scripts never enable scripted combat."""
    def __init__(self, data=_doc_new_sentinel):
        if data is _doc_new_sentinel:
            data = {"team": {}}
        self._raw = _doc_copy.deepcopy(data)
        self.source_path = None
        self.slots = [None] * 6
        self.support_slot = 4
        self._slot_keys = {}
        self.positions = {}
        self.grid_size = (3, 2)
        errors = self._schema_errors()
        if errors:
            raise ValidationError(errors)
        metadata = self._raw.get("_mah_config_editor", {})
        self._saved_fight = _doc_new_sentinel
        if "fight" in self._raw:
            self._saved_fight = _doc_copy.deepcopy(self._raw["fight"])
        elif "saved_fight" in metadata:
            self._saved_fight = _doc_copy.deepcopy(metadata["saved_fight"])
        team = self._raw["team"]
        if "LEADER" in team:
            self.slots[0] = _doc_copy.deepcopy(team["LEADER"])
            self._slot_keys[1] = "LEADER"
        # Production Formation counts insertion order, not the numeric key's value.
        slot = 1
        for key, value in team.items():
            if key in ("LEADER", "community"):
                continue
            slot += 1
            if key == "SUPPORT":
                self.support_slot = slot
            if _doc_role(key) and slot <= 6:
                self.slots[slot - 1] = _doc_copy.deepcopy(value)
                self._slot_keys[slot] = key
            elif _doc_role(key):
                raise ValidationError("队伍条目顺序超出六槽位，无法安全编辑。")
        raw_pos = self._position_data()
        self._position_template = _doc_copy.deepcopy(raw_pos)
        coordinates = {int(k): tuple(int(n) for n in v) for k, v in raw_pos.items()
                       if k in ("1", "2", "3", "4")}
        if "leader_cell" in metadata:
            dx, dy = metadata["leader_cell"]
        else:
            # Older files only record relative cells; retain their normalization.
            dx = -min([0] + [p[0] for p in coordinates.values()])
            dy = -min([0] + [p[1] for p in coordinates.values()])
        self.positions = {k: (x + dx, y + dy) for k, (x, y) in coordinates.items()}
        default_grid = (3, 3) if "_mah_config_editor" in self._raw else (3, 2)
        self.grid_size = tuple(metadata.get("grid_size", default_grid))
        if self.positions:
            self.grid_size = (max(self.grid_size[0], max(p[0] for p in self.positions.values()) + 1),
                              max(self.grid_size[1], max(p[1] for p in self.positions.values()) + 1))
        self._initial_support = self.support_slot
        self._initial_presence = tuple(v is not None for v in self.slots)

    @classmethod
    def new(cls):
        return cls()

    @classmethod
    def load(cls, path):
        path = _DocPath(path)
        try:
            def invalid_constant(value):
                raise ValidationError(f"JSON 包含非法数值：{value}")
            data = _doc_json.loads(path.read_text(encoding="utf-8-sig"),
                                   object_pairs_hook=_doc_pairs, parse_constant=invalid_constant)
            document = cls(data)
        except (OSError, UnicodeError, _doc_json.JSONDecodeError) as exc:
            raise ValidationError(f"无法读取配置文件：{exc}") from exc
        document.source_path = path
        return document

    def _position_data(self):
        metadata = self._raw.get("_mah_config_editor", {})
        if isinstance(metadata, dict) and "positions" in metadata:
            return metadata["positions"]
        fight = self._raw.get("fight")
        if isinstance(fight, dict) and "pos" in fight:
            return fight["pos"]
        return {str(slot): list(point)
                for slot, point in default_initial_positions(3, 2).items()}

    def _schema_errors(self):
        data = self._raw
        if not isinstance(data, dict):
            return ["配置顶层必须是 JSON 对象。"]
        errors = []
        if not isinstance(data.get("team"), dict):
            errors.append("team 必须是 JSON 对象。")
        metadata = data.get("_mah_config_editor", {})
        if "_mah_config_editor" in data:
            if not isinstance(metadata, dict):
                errors.append("_mah_config_editor 已被其他数据占用，不能安全覆盖。")
            elif type(metadata.get("version")) is not int or metadata["version"] != 1:
                errors.append("不支持此 _mah_config_editor 版本，不能安全覆盖。")
            else:
                grid = metadata.get("grid_size", [3, 3])
                if not (isinstance(grid, list) and len(grid) == 2
                        and all(type(n) is int and n > 0 for n in grid)):
                    errors.append("编辑器 grid_size 必须是两个正整数。")
                if "leader_cell" in metadata:
                    cell = metadata["leader_cell"]
                    if not (isinstance(cell, list) and len(cell) == 2
                            and all(type(n) is int and n >= 0 for n in cell)):
                        errors.append("编辑器 leader_cell 必须是两个非负整数。")
                    elif not errors and not (cell[0] < grid[0] and cell[1] < grid[1]):
                        errors.append("编辑器队长格 leader_cell 必须位于棋盘内。")
                if ("fight" in data and "saved_fight" in metadata
                        and _doc_json.dumps(data["fight"], sort_keys=True, ensure_ascii=False)
                        != _doc_json.dumps(metadata["saved_fight"], sort_keys=True, ensure_ascii=False)):
                    errors.append("配置同时包含两份不同的战斗脚本，无法安全覆盖已有备份。")
        if errors:
            return errors
        for key, value in data["team"].items():
            if _doc_role(key) and not isinstance(value, dict):
                errors.append(f"队伍 {key} 必须是角色对象。")
        pos = self._position_data()
        if not isinstance(pos, dict):
            errors.append("初始站位必须是 JSON 对象。")
        else:
            for key, value in pos.items():
                if key in ("5", "6"):
                    errors.append("候补 5、6 号槽位不能写入初始站位。")
                elif key in ("1", "2", "3", "4") and not (
                        isinstance(value, list) and len(value) == 2
                        and all(_doc_integer(n) for n in value)):
                    errors.append(f"第 {key} 槽位初始站位必须是两个整数坐标。")
            if "1" in pos and pos["1"] != [0, 0]:
                errors.append("队长相对坐标必须是 [0, 0]。")
            if not errors and "leader_cell" in metadata:
                cell = metadata["leader_cell"]
                width, height = metadata.get("grid_size", [3, 3])
                for key in ("1", "2", "3", "4"):
                    if key in pos and not (0 <= pos[key][0] + cell[0] < width
                                           and 0 <= pos[key][1] + cell[1] < height):
                        errors.append(f"第 {key} 槽位的元数据站位超出棋盘。")
        # Old action schemas are archived verbatim, never validated or executed here.
        return errors

    def _check_slot(self, slot):
        if not isinstance(slot, int) or isinstance(slot, bool) or not 1 <= slot <= 6:
            raise ValidationError("角色槽位必须是 1–6。")

    def get_slot(self, slot):
        self._check_slot(slot)
        return self.slots[slot - 1]

    def _positions_for_filled_slots(self, slots, filled):
        positions = dict(self.positions)
        occupied = {point for number, point in positions.items()
                    if number not in filled and slots[number - 1] is not None}
        width, height = self.grid_size
        for number in sorted(filled):
            point = positions.get(number)
            if point is None or point in occupied:
                point = next(((x, y) for y in range(height) for x in range(width)
                              if (x, y) not in occupied), None)
                if point is None:
                    raise ValidationError('棋盘没有空格，请先扩大棋盘再添加角色。')
            positions[number] = point
            occupied.add(point)
        return positions

    def set_character(self, slot, name, variant_id=None, element=None):
        self._check_slot(slot)
        if name is None or (isinstance(name, str) and not name.strip()):
            self.slots[slot - 1] = None
            return
        if not isinstance(name, str):
            raise ValidationError("角色名称必须是文字。")
        if element and variant_id is not None:
            raise ValidationError("低星属性与高星卡面编号不能同时设置。")
        character = _doc_copy.deepcopy(self.slots[slot - 1] or {})
        character["name"] = name.strip()
        if element:
            if not isinstance(element, str):
                raise ValidationError("角色属性必须是文字。")
            character["element"] = element.strip()
            character.pop("id", None)
        elif variant_id is not None:
            if isinstance(variant_id, bool) or not str(variant_id).isdigit() or int(variant_id) < 1:
                raise ValidationError("卡面编号必须是正整数。")
            character["id"] = int(variant_id)
            character.pop("element", None)
        else:
            character.pop("id", None)
            character.pop("element", None)
        slots = list(self.slots)
        slots[slot - 1] = character
        filled = {slot} if slot <= 4 and self.slots[slot - 1] is None else set()
        positions = self._positions_for_filled_slots(slots, filled)
        self.slots, self.positions = slots, positions

    def set_ar(self, slot, key):
        self._check_slot(slot)
        if self.slots[slot - 1] is None:
            raise ValidationError("请先为该槽位选择角色，再设置 AR。")
        if key is not None and not isinstance(key, str):
            raise ValidationError("AR 名称必须是文字。")
        self.slots[slot - 1]["AR"] = key or None

    def set_support_slot(self, n):
        self._check_slot(n)
        if n == 1:
            raise ValidationError("队长不能作为助战槽位，请选择 2–6。")
        old = self.support_slot
        if old != n:
            slots = list(self.slots)
            slots[old - 1], slots[n - 1] = slots[n - 1], slots[old - 1]
            filled = {number for number in (old, n) if number <= 4
                      and self.slots[number - 1] is None and slots[number - 1] is not None}
            positions = self._positions_for_filled_slots(slots, filled)
            self.slots, self.positions = slots, positions
            self.support_slot = n

    def move_slot(self, slot, x, y):
        self._check_slot(slot)
        if slot > 4:
            raise ValidationError("候补 5、6 号槽位不能放到战场上。")
        if self.slots[slot - 1] is None:
            raise ValidationError("请先选择角色，再调整站位。")
        if not all(_doc_integer(n) for n in (x, y)):
            raise ValidationError("站位必须使用整数网格坐标。")
        x, y = int(x), int(y)
        if not (0 <= x < self.grid_size[0] and 0 <= y < self.grid_size[1]):
            raise ValidationError("站位超出当前棋盘，请先扩大棋盘。")
        previous = self.positions.get(slot)
        for other, position in list(self.positions.items()):
            if other != slot and position == (x, y) and self.slots[other - 1] is not None:
                if previous is None:
                    raise ValidationError("当前角色没有原站位，无法交换。")
                self.positions[other] = previous
        self.positions[slot] = (x, y)

    def resize_grid(self, w, h):
        if not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in (w, h)):
            raise ValidationError("棋盘宽高必须为正整数。")
        if any((x >= w or y >= h) and self.slots[slot - 1] is not None
               for slot, (x, y) in self.positions.items() if slot <= 4):
            raise ValidationError("缩小棋盘会裁掉已有站位，请先移动角色。")
        self.positions = {slot: (x, y) for slot, (x, y) in self.positions.items()
                          if x < w and y < h}
        self.grid_size = (w, h)

    def apply_default_positions(self):
        positions = default_initial_positions(*self.grid_size)
        if positions is None:
            raise ValidationError("当前棋盘没有已核实的默认开局站位，请手动调整。")
        self.positions = positions

    def _team_dict(self):
        original = self._raw["team"]
        presence = tuple(v is not None for v in self.slots)
        if self.support_slot == self._initial_support and presence == self._initial_presence:
            team = _doc_copy.deepcopy(original)
            for slot, key in self._slot_keys.items():
                team[key] = _doc_copy.deepcopy(self.slots[slot - 1])
            return team
        roles = [("LEADER" if slot == 1 else "SUPPORT" if slot == self.support_slot else str(slot),
                  _doc_copy.deepcopy(character))
                 for slot, character in enumerate(self.slots, 1) if character is not None]
        team = {}
        role_iter = iter(roles)
        role_keys = [key for key in original if _doc_role(key)]
        for key, value in original.items():
            if _doc_role(key):
                replacement = next(role_iter, None)
                if replacement:
                    team[replacement[0]] = replacement[1]
                if key == role_keys[-1]:
                    # Additional members precede trailing metadata, preserving runtime positions.
                    team.update(role_iter)
            else:
                team[key] = _doc_copy.deepcopy(value)
        team.update(role_iter)
        return team

    def to_dict(self):
        output = _doc_copy.deepcopy(self._raw)
        output["team"] = self._team_dict()
        output.pop("fight", None)  # A nonempty fight would make MAH execute a JSON script.
        positions = _doc_copy.deepcopy(self._position_template)
        for slot in (1, 2, 3, 4):
            if slot not in self.positions:
                positions.pop(str(slot), None)
        origin = self.positions.get(1, (0, 0))
        for slot, (x, y) in self.positions.items():
            if slot not in (1, 2, 3, 4):
                continue
            value = [x - origin[0], y - origin[1]]
            key = str(slot)
            if positions.get(key) != value:
                positions[key] = value
        metadata = _doc_copy.deepcopy(output.get("_mah_config_editor", {}))
        metadata.update(version=1, grid_size=list(self.grid_size),
                        leader_cell=list(origin), positions=positions)
        if self._saved_fight is not _doc_new_sentinel:
            metadata["saved_fight"] = _doc_copy.deepcopy(self._saved_fight)
        output["_mah_config_editor"] = metadata
        return output

    def validate(self):
        errors = self._schema_errors()
        if len(self.slots) != 6:
            return errors + ["队伍必须包含六个槽位。"]
        if not isinstance(self.support_slot, int) or not 2 <= self.support_slot <= 6:
            errors.append("助战槽位必须为 2–6。")
        for slot, character in enumerate(self.slots, 1):
            if character is None:
                if slot in (1, self.support_slot):
                    errors.append(f"请为{'队长' if slot == 1 else '助战'}选择角色。")
                continue
            if not isinstance(character, dict):
                errors.append(f"第 {slot} 槽位必须是角色对象。")
                continue
            if not isinstance(character.get("name"), str) or not character["name"].strip():
                errors.append(f"第 {slot} 槽位缺少角色名称。")
            element, variant = character.get("element"), character.get("id")
            if element:
                if not isinstance(element, str) or not element.strip() or variant is not None:
                    errors.append(f"第 {slot} 槽位的低星属性与卡面编号不能同时设置。")
            elif isinstance(variant, bool) or not str(variant).isdigit() or int(variant) < 1:
                errors.append(f"第 {slot} 槽位缺少有效卡面编号或低星属性。")
            if character.get("AR") is not None and not isinstance(character["AR"], str):
                errors.append(f"第 {slot} 槽位的 AR 必须为名称或 null。")
            if slot <= 4 and slot not in self.positions:
                errors.append(f"第 {slot} 槽位缺少初始站位。")
        occupied = [i for i, value in enumerate(self.slots, 1) if value is not None]
        if occupied and any(self.slots[i - 1] is None for i in range(1, max(occupied))):
            errors.append("已选队员前不能留空槽位，否则运行时会改变助战及队员位置。")
        cells = {}
        if not (isinstance(self.grid_size, (tuple, list)) and len(self.grid_size) == 2
                and all(isinstance(n, int) and not isinstance(n, bool) and n > 0
                        for n in self.grid_size)):
            return errors + ["棋盘宽高必须为正整数。"]
        w, h = self.grid_size
        for slot, point in self.positions.items():
            if slot not in (1, 2, 3, 4) or not isinstance(point, (tuple, list)) or len(point) != 2:
                errors.append("站位只允许 1–4 号角色的二维坐标。")
                continue
            x, y = point
            if not all(_doc_integer(n) for n in point) or not (0 <= x < w and 0 <= y < h):
                errors.append(f"第 {slot} 槽位的站位无效或超出棋盘。")
                continue
            if self.slots[slot - 1] is not None:
                if tuple(point) in cells:
                    errors.append(f"第 {slot} 与第 {cells[tuple(point)]} 槽位站位重叠。")
                cells[tuple(point)] = slot
        if not errors:
            pos = 1
            for key in self._team_dict():
                if key not in ("LEADER", "community"):
                    pos += 1
                    if key == "SUPPORT":
                        if pos != self.support_slot:
                            errors.append("队伍未知字段改变了助战位置，请勿在队员之间插入额外字段。")
                        break
        return errors

    def save(self, path):
        errors = self.validate()
        if errors:
            raise ValidationError(errors)
        destination = _DocPath(path)
        temporary = None
        try:
            text = _doc_json.dumps(self.to_dict(), ensure_ascii=False, indent=4, allow_nan=False) + "\n"
            with _doc_tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                    dir=destination.parent, prefix=".mah-config-", suffix=".tmp", delete=False) as stream:
                temporary = stream.name
                stream.write(text)
                stream.flush()
                _doc_os.fsync(stream.fileno())
            _doc_os.replace(temporary, destination)
        except (OSError, TypeError, ValueError) as exc:
            raise ValidationError(f"配置保存失败，原文件未改动：{exc}") from exc
        finally:
            if temporary and _doc_os.path.exists(temporary):
                _doc_os.unlink(temporary)
        self.source_path = destination

    def rename(self, path):
        """Move an existing JSON file in its own directory without overwriting another file."""
        if self.source_path is None:
            raise ValidationError("请先保存配置，再重命名文件。")
        source = _DocPath(self.source_path).absolute()
        destination = _DocPath(path).absolute()
        try:
            if not source.is_file():
                raise ValidationError("原配置文件不存在，无法重命名。")
            if destination.suffix.lower() != ".json":
                raise ValidationError("新文件名必须以 .json 结尾。")
            if source.parent.resolve() != destination.parent.resolve():
                raise ValidationError("重命名只能在原文件所在文件夹内进行。")
            if source == destination and source.name == destination.name:
                return
            if _doc_os.path.lexists(destination):
                raise ValidationError("目标文件名已存在，请换一个名称。")
            if _doc_os.name == "nt":
                # Windows rename is atomic and refuses an existing destination.
                _doc_os.rename(source, destination)
            else:
                # POSIX rename overwrites; a same-directory link reserves the name atomically.
                _doc_os.link(source, destination)
                try:
                    _doc_os.unlink(source)
                except OSError:
                    _doc_os.unlink(destination)
                    raise
        except OSError as exc:
            raise ValidationError(f"重命名失败：{exc}") from exc
        self.source_path = destination


import json
from pathlib import Path


class CatalogError(ValueError):
    """The chosen folder does not contain usable MAH resource indexes."""


class CharacterOption:
    def __init__(self, name, variant_id, element, rarity, weapon, image_path):
        self.name = name
        self.variant_id = variant_id
        self.element = element
        self.rarity = rarity
        self.weapon = weapon
        self.image_path = image_path

    @property
    def key(self):
        return (self.name, self.variant_id,
                self.element if self.variant_id is None else None)

    @property
    def label(self):
        form = f"{self.variant_id:02d}" if self.variant_id is not None else self.element
        parts = [f"{self.name} / {form or '?'}"]
        if self.rarity is not None:
            parts.append(f"{self.rarity}★")
        parts.extend(value for value in (self.element, self.weapon) if value)
        return " · ".join(parts)

    def to_character(self):
        if self.variant_id is not None:
            return {"name": self.name, "id": self.variant_id}
        return {"name": self.name, "element": self.element}


class AROption:
    def __init__(self, key, jp_name="", rarity=None, image_path=None):
        self.key = key
        self.jp_name = jp_name
        self.rarity = rarity
        self.image_path = image_path

    @property
    def label(self):
        return self.key


def _catalog_int(value):
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number > 0 and str(value).strip().isdigit() else None


def _catalog_read_index(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise CatalogError(f"缺少必需的资源索引：{path.name}（{path.parent}）") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CatalogError(f"无法读取资源索引 {path.name}：{exc}") from exc
    if not isinstance(data, dict):
        raise CatalogError(f"资源索引 {path.name} 格式错误：顶层必须是 JSON 对象。")
    return data


def _catalog_first_image(folder):
    suffixes = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    try:
        return next((path for path in sorted(folder.iterdir(), key=lambda p: (
                        p.suffix.lower() != '.png', p.name.casefold()))
                     if path.is_file() and path.suffix.lower() in suffixes), None)
    except OSError:
        return None


def _catalog_image_path(raw_path, image_root, category):
    """Relocate legacy paths inside this catalogue; never open outside files."""
    raw = str(raw_path or "").strip().strip('"\'').replace("\\", "/")
    if not raw or "://" in raw:
        return None
    parts = [part for part in raw.split("/") if part and part != "."]
    if ".." in parts:
        return None
    if not parts or parts[0] != category:
        # Historical indexes contain absolute paths or prefixes ending in image/.
        starts = [i for i, part in enumerate(parts) if part == category and
                  (i > 0 and parts[i - 1].lower() == "image")]
        absolute = raw.startswith("/") or (len(raw) > 2 and raw[1] == ":")
        if not starts and absolute:
            starts = [i for i, part in enumerate(parts) if part == category]
        if not starts:
            return None
        parts = parts[starts[-1]:]
    try:
        root = image_root.resolve()
        candidate = root.joinpath(*parts).resolve()
        if not candidate.is_relative_to(root):
            return None
        if candidate.is_file():
            return candidate if candidate.suffix.lower() in {
                ".png", ".jpg", ".jpeg", ".webp", ".bmp"} else None
        if not candidate.is_dir():
            return None
        image = _catalog_first_image(candidate / "default") or _catalog_first_image(candidate)
        if image is not None:
            return image if image.resolve().is_relative_to(root) else None
        for folder in sorted(candidate.iterdir(), key=lambda p: p.name.casefold()):
            if folder.is_dir() and folder.name != "default" and folder.resolve().is_relative_to(root):
                image = _catalog_first_image(folder)
                if image is not None and image.resolve().is_relative_to(root):
                    return image
    except (OSError, ValueError, RuntimeError):
        return None
    return None


class ResourceCatalog:
    def __init__(self, root, index_dir, image_root, characters, ars):
        self.root = root
        self.index_dir = index_dir
        self.image_root = image_root
        self.characters = characters
        self.ars = ars

    @classmethod
    def from_root(cls, path):
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            raise CatalogError(f"资源目录不存在或不是文件夹：{root}")
        direct_image = root / "base" / "image" if (root / "base").is_dir() else root / "image"
        layouts = [
            (root / "index", direct_image),
            (root / "resource" / "index", root / "resource" / "base" / "image"),
            (root / "assets" / "resource" / "index", root / "assets" / "resource" / "base" / "image"),
            (root / "assets" / "index", root / "assets" / "resource" / "base" / "image"),
        ]
        required = ("characters.json", "ar.json")
        layout = next(((index, image) for index, image in layouts
                       if all((index / name).is_file() for name in required)), None)
        if layout is None:
            index_dir = next((index for index, _ in layouts if index.is_dir()), root / "index")
            missing = [name for name in required if not (index_dir / name).is_file()]
            raise CatalogError(f"缺少必需的资源索引：{'、'.join(missing)}（{index_dir}）。请选择 mah_res 或 MAH 安装目录。")
        index_dir, image_root = layout
        high = _catalog_read_index(index_dir / "characters.json")
        ar_data = _catalog_read_index(index_dir / "ar.json")
        low_path = index_dir / "characters_lowstar.json"
        low = _catalog_read_index(low_path) if low_path.is_file() else {}
        characters = []
        for name, forms in high.items():
            if not isinstance(forms, dict):
                continue
            for variant, info in forms.items():
                variant_id = _catalog_int(variant)
                if variant_id is None or not isinstance(info, dict):
                    continue
                characters.append(CharacterOption(
                    name, variant_id, str(info.get("element") or "").strip() or None,
                    _catalog_int(info.get("rarity")), str(info.get("weapon") or ""),
                    _catalog_image_path(info.get("path"), image_root, "character")))
        for name, info in low.items():
            if not isinstance(info, dict):
                continue
            for element, form in info.items():
                if not isinstance(form, dict) or "path" not in form:
                    continue
                weapon = form.get("weapon", info.get("weapon", ""))
                characters.append(CharacterOption(
                    name, None, element, _catalog_int(form.get("rarity", info.get("rarity"))),
                    str(weapon or ""), _catalog_image_path(form.get("path"), image_root, "character")))
        characters.sort(key=lambda option: (option.name.casefold(), option.variant_id or 0, option.element or ""))
        ars = [AROption(key, str(info.get("jp_rawname") or ""), _catalog_int(info.get("rarity")),
                        _catalog_image_path(info.get("path"), image_root, "ar"))
               for key, info in ar_data.items() if isinstance(info, dict)]
        ars.sort(key=lambda option: option.key.casefold())
        return cls(root, index_dir, image_root, characters, ars)

    def find_character(self, name, variant_id=None, element=None):
        matches = [option for option in self.characters if option.name == name]
        if variant_id is not None:
            variant_id = _catalog_int(variant_id)
            if variant_id is None:
                return None
            return next((option for option in matches if option.variant_id == variant_id), None)
        if element:
            return next((option for option in matches
                         if option.variant_id is None and option.element == element), None)
        return matches[0] if len(matches) == 1 else None

    def find_ar(self, key):
        return next((option for option in self.ars if option.key == key), None)


def auto_discover(search_root=None):
    if search_root is not None:
        roots = [Path(search_root).resolve()]
    else:
        roots = [Path.cwd().resolve(), Path(__file__).resolve().parents[2]]
    candidates = list(roots)
    for root in roots:
        candidates.extend((root / "mah_res", root, root.parent, root.parent / "MAH"))
    seen = set()
    for candidate in candidates:
        key = str(candidate.resolve()).casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            return ResourceCatalog.from_root(candidate)
        except (CatalogError, OSError, ValueError):
            continue
    return None


def default_config_dir(context=None):
    """Use MAH's runtime data root, independently of the launch working folder."""
    candidates = []
    if context is not None:
        try:
            service = context.service_coordinator.config_service
            bundle = service.get_bundle_info_for_config(service.get_current_config())
            if bundle and bundle.get('path'):
                candidates.append(Path(bundle['path']).resolve())
        except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, OSError):
            pass
    plugin_root = Path(__file__).resolve().parents[2]
    candidates.extend((plugin_root, Path.cwd(), plugin_root.parent / 'MAH', Path.cwd() / 'MAH'))
    for candidate in candidates:
        if candidate.name.lower() in ('assets', 'resource', 'resources'):
            parent = candidate.parent
            if (parent / 'data' / 'auto_combat').is_dir() or (parent / 'agent' / 'utils' / 'proj_path.py').is_file():
                candidate = parent
        directory = candidate / 'data' / 'auto_combat'
        if directory.is_dir() or (candidate / 'agent' / 'utils' / 'proj_path.py').is_file():
            return directory.resolve()
    return plugin_root / 'data' / 'auto_combat'


def discover_config_files(directory):
    """Match the runtime's recursive configuration directory search."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    return sorted((path for path in directory.rglob('*')
                   if path.is_file() and path.suffix.lower() == '.json'),
                  key=lambda path: path.relative_to(directory).as_posix().casefold())


from PySide6.QtCore import QEvent, QMimeData, QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QSpinBox, QSplitter, QToolButton, QVBoxLayout, QWidget,
    QDialog, QDialogButtonBox, QCompleter, QInputDialog, QStyle, QStyleOptionComboBox,
)


_SLOT_COLORS = ('#2878df', '#159ab5', '#8656cf', '#c88712', '#78818d', '#78818d')
_SLOT_MIME = 'application/x-mah-config-slot'
_EDITOR_VERSION = '0.3.4'
# Dimensions below are columns x rows in the friendly half, not the whole map.
# https://wikiwiki.jp/housamo/よくある質問/編成指南
# https://housamo.jp/system/battle
_GRID_PRESETS = (
    ('标准 · 己方 2 行 × 3 列', (3, 2), (3, 4)),
    ('纵长 · 己方 3 行 × 3 列', (3, 3), (3, 6)),
    ('横长 · 己方 2 行 × 5 列', (5, 2), (5, 4)),
    ('广域 · 己方 3 行 × 5 列', (5, 3), (5, 6)),
)


class ArrowComboBox(QComboBox):
    """Draw a theme-aware chevron instead of relying on native QSS arrows."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(58)

    def _arrow_rect(self):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        return self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                          QStyle.SubControl.SC_ComboBoxArrow, self)

    def paintEvent(self, event):
        super().paintEvent(event)
        center = self._arrow_rect().center()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        group = QPalette.ColorGroup.Active if self.isEnabled() else QPalette.ColorGroup.Disabled
        pen = QPen(self.palette().color(group, QPalette.ColorRole.ButtonText), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        path.moveTo(center.x() - 4, center.y() - 2)
        path.lineTo(center.x(), center.y() + 2)
        path.lineTo(center.x() + 4, center.y() - 2)
        painter.drawPath(path)


class ImageComboBox(ArrowComboBox):
    """Keep the internal key as item data; editing text never creates a new key."""

    def __init__(self, placeholder, icon_cache, parent=None):
        super().__init__(parent)
        self._icon_cache = icon_cache
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.setIconSize(QSize(42, 42))
        self.setMaxVisibleItems(9)
        self.setMinimumContentsLength(12)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(52)
        self.lineEdit().setPlaceholderText(placeholder)
        self.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.lineEdit().editingFinished.connect(self._restore_selected_text)
        self.setStyleSheet('QComboBox QAbstractItemView::item { min-height: 48px; }')
        self._configure_popup_views()

    def _configure_popup_views(self):
        # QCompleter owns a separate view; QComboBox.iconSize doesn't reach it.
        completer = self.completer()
        completer.setMaxVisibleItems(self.maxVisibleItems())
        for view in (self.view(), completer.popup()):
            view.setIconSize(self.iconSize())
            view.setMinimumWidth(310)
            view.setTextElideMode(Qt.TextElideMode.ElideNone)
            if hasattr(view, 'setUniformItemSizes'):
                view.setUniformItemSizes(True)
            if hasattr(view, 'setWordWrap'):
                view.setWordWrap(False)

    def showPopup(self):
        self._configure_popup_views()
        super().showPopup()

    def _restore_selected_text(self):
        # A partially typed search must not silently replace a valid selection.
        if self.currentIndex() >= 0:
            self.setEditText(self.itemText(self.currentIndex()))

    def _icon(self, path):
        if path is None:
            return QIcon()
        key = str(path)
        if key not in self._icon_cache:
            pixmap = QPixmap(key)
            self._icon_cache[key] = QIcon(pixmap.scaled(
                48, 48, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )) if not pixmap.isNull() else QIcon()
        return self._icon_cache[key]

    def set_options(self, options, placeholder):
        blocked = self.blockSignals(True)
        self.clear()
        self.addItem(placeholder, None)
        for option in options:
            self.addItem(self._icon(option.image_path), option.label, option)
            tooltip = option.label
            if getattr(option, 'jp_name', ''):
                tooltip += '\n' + option.jp_name
            self.setItemData(self.count() - 1, tooltip, Qt.ItemDataRole.ToolTipRole)
        self.setCurrentIndex(0)
        self.blockSignals(blocked)
        self._configure_popup_views()

    def set_option(self, option):
        if option is None:
            self.setCurrentIndex(0)
            return
        for index in range(1, self.count()):
            candidate = self.itemData(index)
            if candidate is not None and candidate.key == option.key:
                self.setCurrentIndex(index)
                return
        self.addItem(self._icon(option.image_path), option.label + ' [索引缺失]', option)
        self.setCurrentIndex(self.count() - 1)


class SlotBadge(QLabel):
    def __init__(self, slot, parent=None):
        super().__init__(str(slot), parent)
        self.slot = slot
        self._start = QPoint()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(36, 40)
        self.setStyleSheet('border-radius: 18px; color: white; font-size: 18px; '
                           'font-weight: bold; background: ' + _SLOT_COLORS[slot - 1] + ';')
        self.setToolTip('拖到右侧网格中放置' if slot <= 4 else '候补角色不预设初始战场位置')

    def mousePressEvent(self, event):
        self._start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.slot <= 4 and event.buttons() & Qt.MouseButton.LeftButton:
            if (event.position().toPoint() - self._start).manhattanLength() >= QApplication.startDragDistance():
                drag = QDrag(self)
                mime = QMimeData()
                mime.setData(_SLOT_MIME, str(self.slot).encode('ascii'))
                drag.setMimeData(mime)
                drag.setPixmap(self.grab())
                drag.exec(Qt.DropAction.MoveAction)
                return
        super().mouseMoveEvent(event)


class SlotRow(QFrame):
    character_changed = Signal(int, object)
    ar_changed = Signal(int, object)
    cleared = Signal(int)

    def __init__(self, slot, icon_cache, parent=None):
        super().__init__(parent)
        self.slot = slot
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 5, 0, 5)
        layout.setSpacing(8)
        self.badge = SlotBadge(slot, self)
        layout.addWidget(self.badge)
        self.role_label = QLabel(self)
        self.role_label.setMinimumWidth(46)
        layout.addWidget(self.role_label)
        self.character_combo = ImageComboBox('选择角色 / 输入英文筛选', icon_cache, self)
        self.ar_combo = ImageComboBox('选择 AR / 输入英文筛选', icon_cache, self)
        self.ar_combo.setToolTip('未指定 AR：助战不按 AR 筛选；自有角色跳过 AR 装备设置。')
        layout.addWidget(self.character_combo, 1)
        layout.addWidget(self.ar_combo, 1)
        self.clear_button = QToolButton(self)
        self.clear_button.setText('×')
        self.clear_button.setToolTip('清空这个槽位')
        layout.addWidget(self.clear_button)
        self.character_combo.currentIndexChanged.connect(
            lambda _index: self.character_changed.emit(self.slot, self.character_combo.currentData()))
        self.ar_combo.currentIndexChanged.connect(
            lambda _index: self.ar_changed.emit(self.slot, self.ar_combo.currentData()))
        self.clear_button.clicked.connect(lambda: self.cleared.emit(self.slot))

    def set_role(self, support_slot):
        role = '队长' if self.slot == 1 else ('候补' if self.slot >= 5 else '队员')
        if self.slot == support_slot:
            role = '助战' + ('·候补' if self.slot >= 5 else '')
        self.role_label.setText(role)


class BattleGrid(QWidget):
    moved = Signal(int, int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.document = None
        self.portraits = {}
        self._drag_slot = None
        self._start = QPoint()
        self.setMinimumSize(280, 280)
        self.setAcceptDrops(True)
        self.setToolTip('将 1–4 号角色拖入网格，记录开局实际位置；重叠时交换。候补不放入战场。')

    def sizeHint(self):
        return QSize(390, 460)

    def _leader_point(self):
        return self.document.positions.get(1, (0, 0)) if self.document else (0, 0)

    def _bounds(self):
        columns, rows = self.document.grid_size if self.document else (3, 3)
        return 0, 0, columns, rows

    def _geometry(self):
        min_x, min_y, max_x, max_y = self._bounds()
        columns, rows = max_x - min_x, max_y - min_y
        cell = max(1.0, min((self.width() - 20) / columns, (self.height() - 20) / rows))
        return (cell, (self.width() - columns * cell) / 2 - min_x * cell,
                (self.height() - rows * cell) / 2 - min_y * cell)

    def _cell_rect(self, x, y):
        cell, left, top = self._geometry()
        return QRectF(left + x * cell + 3, top + y * cell + 3, cell - 6, cell - 6)

    def slot_rect(self, slot):
        if self.document is None or slot not in range(1, 5):
            return None
        if not self.document.slots[slot - 1]:
            return None
        position = self.document.positions.get(slot)
        return self._cell_rect(*position) if position is not None else None

    def _cell_at(self, point):
        cell, left, top = self._geometry()
        x, y = int((point.x() - left) // cell), int((point.y() - top) // cell)
        _, _, columns, rows = self._bounds()
        return (x, y) if 0 <= x < columns and 0 <= y < rows else None

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        _, _, columns, rows = self._bounds()
        for y in range(rows):
            for x in range(columns):
                painter.setBrush(self.palette().alternateBase())
                painter.setPen(QPen(self.palette().mid().color(), 1))
                painter.drawRoundedRect(self._cell_rect(x, y), 6, 6)
        if self.document is not None:
            for slot in range(1, 5):
                rect = self.slot_rect(slot)
                if rect is None:
                    continue
                path = self.portraits.get(slot)
                if path:
                    pixmap = QPixmap(str(path))
                    if not pixmap.isNull():
                        size = max(1, int(min(rect.width(), rect.height()) - 16))
                        pixmap = pixmap.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation)
                        painter.drawPixmap(int(rect.center().x() - pixmap.width() / 2),
                                           int(rect.center().y() - pixmap.height() / 2), pixmap)
                painter.setBrush(QColor(_SLOT_COLORS[slot - 1]))
                painter.setPen(Qt.PenStyle.NoPen)
                number = QRectF(rect.left() + 4, rect.top() + 4, 25, 25)
                painter.drawEllipse(number)
                painter.setPen(QColor('white'))
                painter.drawText(number, Qt.AlignmentFlag.AlignCenter, str(slot))
                if slot == self.document.support_slot:
                    dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
                    painter.fillRect(QRectF(rect.left(), rect.bottom() - 23, rect.width(), 23),
                                     QColor('#5b431a' if dark else '#fff0c5'))
                    painter.setPen(QColor('#ffda83' if dark else '#725000'))
                    painter.drawText(QRectF(rect.left(), rect.bottom() - 23, rect.width(), 23),
                                     Qt.AlignmentFlag.AlignCenter, '助战')
        painter.end()

    def mousePressEvent(self, event):
        self._drag_slot = None
        self._start = event.position().toPoint()
        for slot in range(1, 5):
            rect = self.slot_rect(slot)
            if rect is not None and rect.contains(event.position()):
                self._drag_slot = slot
                break
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_slot and event.buttons() & Qt.MouseButton.LeftButton:
            if (event.position().toPoint() - self._start).manhattanLength() >= QApplication.startDragDistance():
                drag = QDrag(self)
                mime = QMimeData()
                mime.setData(_SLOT_MIME, str(self._drag_slot).encode('ascii'))
                drag.setMimeData(mime)
                drag.exec(Qt.DropAction.MoveAction)
                self._drag_slot = None
                return
        super().mouseMoveEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(_SLOT_MIME):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(_SLOT_MIME) and self._cell_at(event.position()) is not None:
            event.acceptProposedAction()

    def dropEvent(self, event):
        try:
            slot = int(bytes(event.mimeData().data(_SLOT_MIME)).decode('ascii'))
        except (ValueError, UnicodeDecodeError):
            return
        cell = self._cell_at(event.position())
        if cell is not None and slot in range(1, 5):
            self.moved.emit(slot, *cell)
            event.acceptProposedAction()


class ConfigEditorWidget(QWidget):
    def __init__(self, parent=None, resource_root=None, data_dir=None):
        super().__init__(parent)
        self.setObjectName('mah_config_editor')
        self.setWindowTitle(f'config 编辑器 · {_EDITOR_VERSION}')
        self.document = ConfigDocument.new()
        self.catalog = None
        self._dirty = False
        self._updating = False
        self._icon_cache = {}
        self._filtered_window = None
        self._dark_theme = None
        self._applying_theme = False
        self._theme_source = None
        self._host_is_dark = None
        self.data_dir = Path(data_dir).resolve() if data_dir else default_config_dir()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        title_row = QHBoxLayout()
        title = QLabel(f'config 编辑器 · {_EDITOR_VERSION}', self)
        title.setStyleSheet('font-size: 22px; font-weight: bold;')
        title_row.addWidget(title)
        title_row.addStretch(1)
        for text, callback in [('新建', self.new_document), ('打开配置', self._open_clicked),
                               ('保存 JSON', self._save_clicked), ('另存为', self._save_as_clicked),
                               ('重命名', self._rename_clicked),
                               ('预览 JSON', self._preview_clicked)]:
            button = QPushButton(text, self)
            button.clicked.connect(lambda _checked=False, cb=callback: cb())
            title_row.addWidget(button)
        layout.addLayout(title_row)
        self.file_label = QLabel(self)
        self.file_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.file_label)
        note = QLabel('战斗方式：官方自动作战。设置队伍、AR 与助战即可；站位预览不影响自动战斗。', self)
        note.setWordWrap(True)
        layout.addWidget(note)
        config_row = QHBoxLayout()
        config_row.addWidget(QLabel('配置文件', self))
        self.config_combo = ArrowComboBox(self)
        self.config_combo.setEditable(True)
        self.config_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.config_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.config_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.config_combo.setMinimumContentsLength(18)
        self.config_combo.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.config_combo.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.config_combo.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.config_combo.activated.connect(self._config_selected)
        config_row.addWidget(self.config_combo, 1)
        refresh_button = QPushButton('刷新列表', self)
        refresh_button.clicked.connect(self._refresh_config_files)
        config_row.addWidget(refresh_button)
        directory_button = QPushButton('选择配置目录', self)
        directory_button.clicked.connect(self._choose_config_dir)
        config_row.addWidget(directory_button)
        layout.addLayout(config_row)
        source_row = QHBoxLayout()
        self.resource_label = QLabel(self)
        self.resource_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.resource_label.setWordWrap(True)
        source_row.addWidget(self.resource_label, 1)
        self.resource_button = QPushButton('定位资源目录', self)
        self.resource_button.clicked.connect(self._choose_resources)
        source_row.addWidget(self.resource_button)
        layout.addLayout(source_row)
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        layout.addWidget(splitter, 1)
        team_box = QGroupBox('队伍配置', self)
        team_layout = QVBoxLayout(team_box)
        support_row = QHBoxLayout()
        support_row.addWidget(QLabel('助战槽位', self))
        self.support_combo = ArrowComboBox(self)
        for slot in range(2, 7):
            self.support_combo.addItem(str(slot), slot)
        self.support_combo.currentIndexChanged.connect(self._support_changed)
        support_row.addWidget(self.support_combo)
        support_row.addStretch(1)
        team_layout.addLayout(support_row)
        scroll = QScrollArea(team_box)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        contents = QWidget(scroll)
        row_layout = QVBoxLayout(contents)
        row_layout.setContentsMargins(0, 0, 0, 0)
        self.rows = []
        for slot in range(1, 7):
            if slot == 5:
                line = QFrame(contents)
                line.setFrameShape(QFrame.Shape.HLine)
                row_layout.addWidget(line)
            row = SlotRow(slot, self._icon_cache, contents)
            row.character_changed.connect(self._character_changed)
            row.ar_changed.connect(self._ar_changed)
            row.cleared.connect(lambda n: self._character_changed(n, None))
            self.rows.append(row)
            row_layout.addWidget(row)
        row_layout.addStretch(1)
        scroll.setWidget(contents)
        team_layout.addWidget(scroll, 1)
        reserve_note = QLabel('5、6 号为候补，只在队伍列表中显示，不预设战场位置。', self)
        reserve_note.setWordWrap(True)
        team_layout.addWidget(reserve_note)
        splitter.addWidget(team_box)
        position_box = QGroupBox('初始站位预览', self)
        position_layout = QVBoxLayout(position_box)
        preview_hint = QLabel('通常保持默认站位即可；仅在预览与实际开局位置不符时拖动校正。', self)
        preview_hint.setWordWrap(True)
        position_layout.addWidget(preview_hint)
        presets_row = QHBoxLayout()
        presets_row.addWidget(QLabel('网格类型', self))
        self.grid_preset_combo = ArrowComboBox(self)
        for label, size, _whole_map in _GRID_PRESETS:
            self.grid_preset_combo.addItem(label, size)
        self.grid_preset_combo.addItem('自定义尺寸', None)
        self.grid_preset_combo.currentIndexChanged.connect(self._grid_preset_changed)
        presets_row.addWidget(self.grid_preset_combo, 1)
        self.default_positions_button = QPushButton('恢复默认站位', self)
        self.default_positions_button.setToolTip('恢复当前地图的标准开局预览，不影响官方自动战斗。')
        self.default_positions_button.clicked.connect(self._apply_default_positions)
        presets_row.addWidget(self.default_positions_button)
        position_layout.addLayout(presets_row)
        dimensions = QHBoxLayout()
        dimensions.addWidget(QLabel('网格尺寸', self))
        self.columns_spin = QSpinBox(self)
        self.rows_spin = QSpinBox(self)
        for label, spin in [('行', self.rows_spin), ('列', self.columns_spin)]:
            dimensions.addWidget(QLabel(label, self))
            spin.setRange(1, 12)
            spin.setValue(3)
            dimensions.addWidget(spin)
            spin.valueChanged.connect(self._grid_size_changed)
        QWidget.setTabOrder(self.rows_spin, self.columns_spin)
        dimensions.addStretch(1)
        position_layout.addLayout(dimensions)
        self.grid_description_label = QLabel(self)
        self.grid_description_label.setWordWrap(True)
        position_layout.addWidget(self.grid_description_label)
        self.board = BattleGrid(self)
        self.board.moved.connect(self.move_character)
        position_layout.addWidget(self.board, 1)
        position_hint = QLabel('此画布仅供预览和记录，官方自动战斗不会读取这里的站位。\n'
                              '需要校正时可拖动 1–4 号角色，重叠时交换位置。', self)
        position_hint.setWordWrap(True)
        position_layout.addWidget(position_hint)
        splitter.addWidget(position_box)
        splitter.setSizes([650, 390])
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        try:
            self.catalog = ResourceCatalog.from_root(Path(resource_root)) if resource_root else auto_discover()
        except (CatalogError, OSError, ValueError) as error:
            self.status_label.setText(str(error))
        self._populate_options()
        self._refresh_config_files()
        self._sync_ui()
        self._bind_theme()

    def _bind_theme(self):
        try:
            from qfluentwidgets import isDarkTheme, qconfig
        except ImportError:
            pass  # Standalone usage needs only PySide6.
        else:
            self._host_is_dark = isDarkTheme
            self._theme_source = qconfig
            qconfig.themeChanged.connect(self._on_theme_changed)
        QApplication.instance().installEventFilter(self)
        self._apply_theme()

    def _unbind_theme(self):
        if self._theme_source is not None:
            self._theme_source.themeChanged.disconnect(self._on_theme_changed)
            self._theme_source = None
        application = QApplication.instance()
        if application is not None:
            application.removeEventFilter(self)

    def _on_theme_changed(self, *_):
        self._apply_theme()

    def _apply_theme(self, dark=None):
        if self._applying_theme:
            return
        if dark is None:
            dark = (self._host_is_dark() if self._host_is_dark is not None else
                    QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128)
        dark = bool(dark)
        if self._dark_theme == dark:
            return
        self._applying_theme = True
        try:
            self._dark_theme = dark
            colors = ({'bg': '#252525', 'panel': '#2d2d2d', 'control': '#353535',
                       'fg': '#eeeeee', 'muted': '#a8a8a8', 'border': '#595959',
                       'hover': '#424242', 'selection': '#216c85', 'accent': '#32c5e4'} if dark else
                      {'bg': '#f5f5f5', 'panel': '#ffffff', 'control': '#fafafa',
                       'fg': '#202020', 'muted': '#707070', 'border': '#b9b9b9',
                       'hover': '#e9f4f8', 'selection': '#d2edf6', 'accent': '#087da3'})
            palette = QPalette(QApplication.palette())
            for role, value in (
                    (QPalette.ColorRole.Window, 'bg'), (QPalette.ColorRole.WindowText, 'fg'),
                    (QPalette.ColorRole.Base, 'control'), (QPalette.ColorRole.AlternateBase, 'panel'),
                    (QPalette.ColorRole.Text, 'fg'), (QPalette.ColorRole.Button, 'control'),
                    (QPalette.ColorRole.ButtonText, 'fg'), (QPalette.ColorRole.Mid, 'border'),
                    (QPalette.ColorRole.Highlight, 'selection'), (QPalette.ColorRole.HighlightedText, 'fg'),
                    (QPalette.ColorRole.PlaceholderText, 'muted'), (QPalette.ColorRole.ToolTipBase, 'panel'),
                    (QPalette.ColorRole.ToolTipText, 'fg')):
                palette.setColor(role, QColor(colors[value]))
            for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText,
                         QPalette.ColorRole.ButtonText):
                palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors['muted']))
            self.setPalette(palette)
            self.board.setPalette(palette)
            self.setStyleSheet('''
                QWidget { color: %(fg)s; background-color: transparent; }
                QWidget#mah_config_editor { background-color: %(bg)s; }
                QLabel { border: none; }
                QGroupBox { background-color: %(panel)s; border: 1px solid %(border)s;
                            border-radius: 8px; margin-top: 10px; padding: 10px; }
                QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; }
                QScrollArea { border: none; background-color: transparent; }
                QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
                    background-color: %(control)s; color: %(fg)s; border: 1px solid %(border)s;
                    border-radius: 5px; padding: 5px; selection-background-color: %(selection)s;
                    selection-color: %(fg)s; }
                QComboBox QLineEdit { background: transparent; border: none; padding: 1px; }
                QComboBox::drop-down { width: 22px; border-left: 1px solid %(border)s; }
                QComboBox::down-arrow { image: none; width: 0; height: 0; }
                QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: %(accent)s; }
                QComboBox:disabled, QSpinBox:disabled, QLineEdit:disabled { color: %(muted)s; }
                QPushButton, QToolButton {
                    background-color: %(control)s; color: %(fg)s; border: 1px solid %(border)s;
                    border-radius: 5px; padding: 5px 9px; }
                QPushButton:hover, QToolButton:hover { background-color: %(hover)s; border-color: %(accent)s; }
                QPushButton:pressed, QToolButton:pressed { background-color: %(selection)s; }
                QPushButton:disabled, QToolButton:disabled { color: %(muted)s; }
                QSplitter::handle { background: %(border)s; width: 3px; }
                QScrollBar:vertical { background: transparent; width: 9px; }
                QScrollBar::handle:vertical { background: %(border)s; min-height: 24px; border-radius: 4px; }
                QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
                QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
                QToolTip { background: %(panel)s; color: %(fg)s; border: 1px solid %(border)s; }
            ''' % colors)
            popup_style = '''QAbstractItemView {
                background-color: %(control)s; color: %(fg)s; border: 1px solid %(border)s;
                selection-background-color: %(selection)s; selection-color: %(fg)s;
                outline: none; }
                QAbstractItemView::item { min-height: 48px; padding: 3px; }
                QAbstractItemView::item:selected { background: %(selection)s; color: %(fg)s; }
            ''' % colors
            for combo in self.findChildren(QComboBox):
                views = [combo.view()]
                if combo.completer() is not None:
                    views.append(combo.completer().popup())
                for view in views:
                    view.setPalette(palette)
                    view.setStyleSheet(popup_style)
                if isinstance(combo, ImageComboBox):
                    combo._configure_popup_views()
            self.board.update()
        finally:
            self._applying_theme = False

    def _refresh_config_files(self):
        try:
            paths = discover_config_files(self.data_dir)
        except OSError as error:
            self.status_label.setText(f'无法读取配置目录：{error}')
            return
        source = self.document.source_path
        blocked = self.config_combo.blockSignals(True)
        try:
            self.config_combo.clear()
            self.config_combo.addItem('选择配置文件（含子文件夹，可输入名称筛选）', None)
            selected = 0
            for path in paths:
                self.config_combo.addItem(path.relative_to(self.data_dir).as_posix(), path)
                if source is not None and path.resolve() == source.resolve():
                    selected = self.config_combo.count() - 1
            if source is not None and not selected:
                self.config_combo.addItem(str(source), source)
                selected = self.config_combo.count() - 1
            self.config_combo.setCurrentIndex(selected)
            self.config_combo.setToolTip(f'配置目录：{self.data_dir}\n包含所有子文件夹中的 JSON 文件。')
        finally:
            self.config_combo.blockSignals(blocked)

    def _config_selected(self, index):
        path = self.config_combo.itemData(index)
        if path is None:
            return
        try:
            if not self.load_file(path):
                self._refresh_config_files()
        except (OSError, ValueError, ValidationError) as error:
            self.status_label.setText(f'无法打开配置：{error}')
            self._refresh_config_files()

    def _choose_config_dir(self):
        path = QFileDialog.getExistingDirectory(self, '选择战斗配置目录（包含子文件夹）', str(self.data_dir))
        if path:
            self.data_dir = Path(path).resolve()
            self._refresh_config_files()
            self._refresh_file_label()

    def _populate_options(self):
        self._updating = True
        try:
            for row in self.rows:
                row.character_combo.set_options(self.catalog.characters if self.catalog else [], '选择角色')
                row.ar_combo.set_options(self.catalog.ars if self.catalog else [], '未指定 AR')
            text = (f'已自动加载资源：{len(self.catalog.characters)} 个角色卡面，{len(self.catalog.ars)} 张 AR'
                    if self.catalog else '未找到游戏资源，请定位 MAH 安装目录；仍可打开并保留已有配置。')
            self.resource_label.setText(text)
            self.resource_label.setToolTip(str(self.catalog.root) if self.catalog else text)
            self.resource_button.setVisible(self.catalog is None)
        finally:
            self._updating = False

    def _character_option(self, info):
        if not info or not info.get('name'):
            return None
        option = self.catalog.find_character(info['name'], info.get('id'), info.get('element')) if self.catalog else None
        if option:
            return option
        variant_id = info.get('id')
        try:
            variant_id = int(variant_id) if variant_id is not None else None
        except (TypeError, ValueError, OverflowError):
            variant_id = None
        return CharacterOption(info['name'], variant_id, info.get('element'), None, '', None)

    def _sync_ui(self):
        self._updating = True
        try:
            for row in self.rows:
                row.character_combo.blockSignals(True)
                row.ar_combo.blockSignals(True)
                try:
                    info = self.document.slots[row.slot - 1]
                    row.character_combo.set_option(self._character_option(info))
                    ar = info.get('AR') if info else None
                    option = (self.catalog.find_ar(ar) if self.catalog else None) if ar else None
                    row.ar_combo.set_option(option or (AROption(ar, None) if ar else None))
                    row.ar_combo.setEnabled(bool(info and info.get('name')))
                    row.set_role(self.document.support_slot)
                finally:
                    row.character_combo.blockSignals(False)
                    row.ar_combo.blockSignals(False)
            self.support_combo.setCurrentIndex(self.support_combo.findData(self.document.support_slot))
            for value, spin in zip(self.document.grid_size, (self.columns_spin, self.rows_spin)):
                spin.setMaximum(max(12, value))
                spin.setValue(value)
            self._sync_grid_preset()
            self.board.document = self.document
            self.board.portraits = {row.slot: getattr(row.character_combo.currentData(), 'image_path', None)
                                    for row in self.rows[:4]}
            self.board.update()
            self._refresh_file_label()
        finally:
            self._updating = False

    def _refresh_file_label(self):
        source = (str(self.document.source_path) if self.document.source_path else
                  f'新配置（尚未保存） · 配置目录：{self.data_dir}')
        self.file_label.setText(('● 未保存修改 · ' if self._dirty else '') + source)
        self.file_label.setToolTip(source)

    def _changed(self):
        self._dirty = True
        self.status_label.clear()
        self._sync_ui()

    def _character_changed(self, slot, option):
        if self._updating:
            return
        try:
            self.document.set_character(slot, option.name if option else None,
                                        option.variant_id if option else None,
                                        option.element if option and option.variant_id is None else None)
            self._changed()
        except (ValueError, ValidationError) as error:
            self.status_label.setText(str(error))
            self._sync_ui()

    def _ar_changed(self, slot, option):
        if not self._updating:
            self.document.set_ar(slot, option.key if option else None)
            self._changed()

    def _support_changed(self, index):
        if self._updating or index < 0:
            return
        try:
            self.document.set_support_slot(self.support_combo.itemData(index))
            self._changed()
        except (ValueError, ValidationError) as error:
            self.status_label.setText(str(error))
            self._sync_ui()

    def move_character(self, slot, x, y):
        try:
            self.document.move_slot(slot, x, y)
        except (ValueError, ValidationError) as error:
            self.status_label.setText(str(error))
            return
        self._changed()

    def _grid_size_changed(self):
        if self._updating:
            return
        try:
            self._resize_preview_grid(self.columns_spin.value(), self.rows_spin.value())
            self._changed()
        except (ValueError, ValidationError) as error:
            self.status_label.setText(str(error))
            self._sync_ui()

    def _resize_preview_grid(self, columns, rows):
        old_positions, old_size = self.document.positions, self.document.grid_size
        old_default = default_initial_positions(*old_size)
        new_default = default_initial_positions(columns, rows)
        try:
            # Standard previews follow the new map automatically. Preserve any
            # imported or manually corrected layout until the user restores it.
            if old_default is not None and old_positions == old_default and new_default is not None:
                self.document.positions = new_default
            self.document.resize_grid(columns, rows)
        except (ValueError, ValidationError):
            self.document.positions, self.document.grid_size = old_positions, old_size
            raise

    def _sync_grid_preset(self):
        size = tuple(self.document.grid_size)
        index = len(_GRID_PRESETS)
        description = f'自定义己方区域：{size[1]} 行 × {size[0]} 列。'
        for number, (_label, friendly_size, whole_map) in enumerate(_GRID_PRESETS):
            if size == friendly_size:
                index = number
                description = (f'己方区域：{size[1]} 行 × {size[0]} 列；'
                               f'完整战场：{whole_map[1]} 行 × {whole_map[0]} 列（含敌方）。')
                break
        blocked = self.grid_preset_combo.blockSignals(True)
        self.grid_preset_combo.setCurrentIndex(index)
        self.grid_preset_combo.blockSignals(blocked)
        self.grid_description_label.setText(description)
        self.default_positions_button.setEnabled(default_initial_positions(*size) is not None)

    def _grid_preset_changed(self, index):
        if self._updating or index < 0:
            return
        size = self.grid_preset_combo.itemData(index)
        if size is None:
            self.rows_spin.setFocus()
            return
        try:
            self._resize_preview_grid(*size)
            self._changed()
        except (ValueError, ValidationError) as error:
            self.status_label.setText(str(error))
            self._sync_ui()

    def _apply_default_positions(self):
        try:
            self.document.apply_default_positions()
            self._changed()
        except (ValueError, ValidationError) as error:
            self.status_label.setText(str(error))

    def _confirm_discard(self):
        if not self._dirty:
            return True
        choice = QMessageBox.question(
            self, '尚有未保存修改', '保存当前配置后再继续？',
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if choice == QMessageBox.StandardButton.Save:
            return self._save_clicked()
        return choice == QMessageBox.StandardButton.Discard

    def new_document(self):
        if not self._confirm_discard():
            return False
        self.document = ConfigDocument.new()
        self._dirty = False
        self.status_label.clear()
        self._sync_ui()
        self._refresh_config_files()
        return True

    def load_file(self, path, check_unsaved=True):
        if check_unsaved and not self._confirm_discard():
            return False
        candidate = ConfigDocument.load(Path(path).resolve())
        self.document = candidate
        self._dirty = False
        self.status_label.setText('已打开配置。本版保存后使用官方自动作战；已有脚本动作将保留为备份。')
        self._sync_ui()
        self._refresh_config_files()
        return True

    def save_file(self, path):
        self.document.save(Path(path))
        self._dirty = False
        self.status_label.setText(f'已保存：{path}')
        self._refresh_file_label()
        self._refresh_config_files()

    def rename_file(self, path):
        self.document.rename(Path(path))
        self.status_label.setText(f'已重命名：{self.document.source_path}')
        self._refresh_file_label()
        self._refresh_config_files()
        return True

    def _rename_clicked(self):
        source = self.document.source_path
        if source is None:
            return self._save_as_clicked()
        name, accepted = QInputDialog.getText(self, '重命名配置', '新文件名（保存在同一文件夹）：',
                                              QLineEdit.EchoMode.Normal, source.name)
        if not accepted:
            return False
        name = name.strip()
        if not name:
            return False
        if not name.lower().endswith('.json'):
            name += '.json'
        try:
            if '/' in name or '\\' in name:
                raise ValidationError('重命名只需填写文件名，请用“另存为”更换文件夹。')
            return self.rename_file(source.with_name(name))
        except (OSError, ValueError, ValidationError) as error:
            QMessageBox.warning(self, '无法重命名', str(error))
            return False

    def _open_clicked(self):
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, '打开作战 JSON 配置', str(self.data_dir), 'JSON (*.json)')
        if path:
            try:
                self.load_file(path, check_unsaved=False)
            except (OSError, ValueError, ValidationError) as error:
                QMessageBox.warning(self, '无法打开', str(error))

    def _save_clicked(self):
        if self.document.source_path is None:
            return self._save_as_clicked()
        try:
            self.save_file(self.document.source_path)
            return True
        except (OSError, ValueError, ValidationError) as error:
            QMessageBox.warning(self, '无法保存', str(error))
            return False

    def _save_as_clicked(self):
        errors = self.document.validate()
        if errors:
            QMessageBox.warning(self, '请完善配置', '\n'.join(errors))
            return False
        initial = self.document.source_path or self.data_dir / 'new_config.json'
        if self.document.source_path is None:
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                QMessageBox.warning(self, '无法创建配置目录', str(error))
                return False
        path, _ = QFileDialog.getSaveFileName(self, '保存作战 JSON 配置', str(initial), 'JSON (*.json)')
        if not path:
            return False
        if not path.lower().endswith('.json'):
            path += '.json'
        try:
            self.save_file(path)
            return True
        except (OSError, ValueError, ValidationError) as error:
            QMessageBox.warning(self, '无法保存', str(error))
            return False

    def _choose_resources(self):
        path = QFileDialog.getExistingDirectory(self, '选择 MAH 安装目录或 mah_res 目录')
        if not path:
            return
        try:
            catalog = ResourceCatalog.from_root(Path(path))
        except (CatalogError, OSError, ValueError) as error:
            QMessageBox.warning(self, '无法读取资源', str(error))
            return
        self.catalog = catalog
        self._icon_cache.clear()
        self._populate_options()
        self._sync_ui()

    def _preview_clicked(self):
        try:
            text = json.dumps(self.document.to_dict(), ensure_ascii=False, indent=4)
        except (ValueError, ValidationError) as error:
            QMessageBox.warning(self, '无法预览', str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('作战 JSON 预览')
        dialog.resize(650, 620)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit(text, dialog)
        editor.setReadOnly(True)
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        # The application-level filter already receives host-window events.
        # Installing it on the host too would ask twice when discarding changes.
        self._filtered_window = window if window is not self else None

    def eventFilter(self, watched, event):
        if watched is QApplication.instance() and event.type() == QEvent.Type.ApplicationPaletteChange:
            self._apply_theme()
        if watched is self._filtered_window and event.type() == QEvent.Type.Close and self._dirty:
            if not self._confirm_discard():
                event.ignore()
                return True
        return super().eventFilter(watched, event)

    def closeEvent(self, event):
        if self._confirm_discard():
            event.accept()
        else:
            event.ignore()


def create_plugin():
    # Lazy host imports also allow this one file to run as a standalone preview.
    from app.core.plugins.plugin_base import PluginBase, PluginMeta

    class ConfigEditorPlugin(PluginBase):
        meta = PluginMeta(plugin_id='mah.config_editor', name='config 编辑器', version=_EDITOR_VERSION,
                          description='图形化编辑作战队伍、AR 与初始站位', icon='EDIT')

        def __init__(self):
            self._ctx = None
            self._widget = None

        def on_load(self, ctx):
            self._ctx = ctx

        def create_widget(self, parent=None):
            if self._widget is None:
                self._widget = ConfigEditorWidget(parent, data_dir=default_config_dir(self._ctx))
            return self._widget

        def on_unload(self):
            if self._widget is not None:
                self._widget._unbind_theme()
                self._widget.deleteLater()
                self._widget = None
            self._ctx = None

        def on_enable_changed(self, enabled):
            pass

    return ConfigEditorPlugin()


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='MAH 作战 config 编辑器（独立预览）')
    parser.add_argument('--resources', type=Path, help='MAH 安装目录或 mah_res 资源目录')
    parser.add_argument('--data-dir', type=Path, help='默认打开和保存 JSON 的目录')
    parser.add_argument('file', nargs='?', type=Path, help='可选：打开已有作战 JSON')
    args = parser.parse_args(argv)
    application = QApplication.instance() or QApplication([])
    widget = ConfigEditorWidget(resource_root=args.resources, data_dir=args.data_dir)
    widget.resize(1120, 760)
    if args.file:
        try:
            widget.load_file(args.file)
        except (OSError, ValueError, ValidationError) as error:
            QMessageBox.warning(widget, '无法打开配置', str(error))
    widget.show()
    return application.exec()


if __name__ == '__main__':
    raise SystemExit(main())
