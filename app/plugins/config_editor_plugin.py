"""Single-file MAH team and combat editor. Only explicit file actions write to disk."""
import copy
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QPoint, QRect, QRegularExpression, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPen, QPixmap, QRegularExpressionValidator, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QGridLayout, QHBoxLayout, QListView, QListWidgetItem, QSizePolicy,
    QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    BodyLabel, CaptionLabel, ComboBox, DropDownPushButton, DropDownToolButton, FluentIcon as FIF,
    FlowLayout, Flyout, FlyoutViewBase, IconWidget, LineEdit, ListWidget, MessageBox, MessageBoxBase,
    PrimaryPushButton, PushButton, ScrollArea, SearchLineEdit, SimpleCardWidget,
    StrongBodyLabel, SubtitleLabel, TogglePushButton, ToolButton, ToolTipFilter,
    TransparentPushButton, isDarkTheme, themeColor,
)


class ValidationError(ValueError):
    def __init__(self, errors):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("\n".join(self.errors))


def _plain_text(source, **values):
    return source.format(**values)


def _doc_pairs(pairs, translate=None):
    _t = translate or _plain_text
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(_t('JSON 中存在重复字段：{p0}', p0=key))
        result[key] = value
    return result


def _doc_role(key):
    return key in ("LEADER", "SUPPORT", "2", "3", "4", "5", "6")


def _doc_valid_id(value):
    if isinstance(value, int) and not isinstance(value, bool):
        try:
            return value > 0 and bool(str(value))
        except ValueError:
            return False
    if not (isinstance(value, str) and value.isascii() and value.isdigit()):
        return False
    try:
        return int(value) > 0
    except ValueError:
        return False


def _doc_same_path(first, second):
    return os.path.normcase(str(first)) == os.path.normcase(str(second))


def _doc_check_links(path, root, translate=None):
    _t = translate or _plain_text

    def is_link(candidate):
        return candidate.is_symlink() or getattr(candidate, "is_junction", lambda: False)()

    if is_link(path):
        raise ValidationError(_t('不能保存或重命名链接文件，请选择普通 JSON 文件。'))
    root = Path(root).absolute()
    resolved_root = root.resolve(strict=True)
    current = path.parent
    while not (_doc_same_path(current, root) or _doc_same_path(current, resolved_root)):
        if is_link(current):
            raise ValidationError(_t('不能通过配置目录中的链接文件夹写入文件，请选择实际文件夹。'))
        if current == current.parent:
            break
        current = current.parent


_doc_new_sentinel = object()


_MOVES = {"L": (-1, 0), "U": (0, -1), "S": (0, 0), "D": (0, 1), "R": (1, 0)}
_BOARD_SIZES = ((2, 3), (3, 3), (2, 5), (3, 5))
_SUPPORT_STATS = ("Level", "S.A.Lv", "Skill", "ATK", "HP")
_SEED_STATS = ("SLevel", "SSkill", "SATK", "SHP")
_SUPPORT_FILTER_KEYS = (*_SUPPORT_STATS, "select_mode", *_SEED_STATS)


def _updated_support(member, edits, _t):
    updated = dict(member)
    for key, value in edits.items():
        if key not in _SUPPORT_FILTER_KEYS:
            raise ValidationError(_t('未知的助战筛选条件：{p0}', p0=key))
        if value is None:
            updated.pop(key, None)
        elif key == "select_mode" and value in ("best", "first"):
            updated[key] = value
        elif key in _SUPPORT_STATS and type(value) is int and value >= 0:
            updated[key] = value
        else:
            raise ValidationError(_t('助战筛选值无效：{p0}', p0=key))
    # The runtime reads normal and seed stats from different character screens.
    if any(key in edits and edits[key] is not None for key in ("Level", "Skill", "ATK", "HP")):
        if any(updated.get(key) is not None for key in _SEED_STATS):
            raise ValidationError(_t('已有种子筛选。请先恢复默认，再设置常规属性。'))
    return updated


def _place_slot(positions, slot, destination):
    """Move one slot, exchanging positions when the destination is occupied."""
    for other, point in positions.items():
        if other != slot and point == destination:
            positions[other] = positions[slot]
            break
    positions[slot] = destination


class CombatPlan:
    """Edit the runtime's fight object, retaining extensions and original turn keys."""

    def __init__(self, raw, frontline, translate):
        self._t = translate
        self.enabled = raw is not _doc_new_sentinel and bool(raw)
        self._automatic = _doc_new_sentinel if self.enabled else raw
        self._script = raw if self.enabled else None
        self.turns = {"opening": [], "loop": []}
        self.read_only_reason = ""
        if raw is not _doc_new_sentinel and raw != {}:
            path = self._read(raw, frontline)
            if path:
                self.read_only_reason = self._t('{p0} 含有无法编辑的作战数据，原脚本会保留。', p0=path)
        # Team-only saves must also round-trip an incomplete script imported from disk.
        self._imported_incomplete = copy.deepcopy(raw) if self.error() else None

    def _read(self, raw, frontline):
        if not isinstance(raw, dict):
            return "fight"
        positions = raw.get("pos")
        if not isinstance(positions, dict) or set(positions) != {str(i + 1) for i in range(frontline)}:
            return "fight.pos"
        for slot, point in positions.items():
            if not (isinstance(point, list) and len(point) == 2 and all(type(n) is int for n in point)):
                return f"fight.pos.{slot}"
        if positions.get("1") != [0, 0] or len(set(map(tuple, positions.values()))) != len(positions):
            return "fight.pos"
        actions = raw.get("action")
        if not isinstance(actions, dict):
            return "fight.action"
        for phase, path, table in (("opening", "fight.action", actions),
                                   ("loop", "fight.action.loop", actions.get("loop", {}))):
            if not isinstance(table, dict):
                return path
            try:
                keys = sorted((key for key in table if key.isdigit()), key=int)
            except ValueError:
                return path
            for index, key in enumerate(keys):
                turn = table[key]
                location = f"{self.turn_label(phase, index)} · {path}.{key}"
                if not isinstance(turn, dict) or str(turn.get("char")) not in ("1", "2", "3", "4"):
                    return location
                steps = turn.get("action")
                if not isinstance(steps, list) or any(not isinstance(s, str) or s not in _MOVES for s in steps):
                    return location + ".action"
                self.turns[phase].append(turn)
        return ""

    def turn_label(self, phase, index):
        name = self._t('开场') if phase == "opening" else self._t('循环')
        return f"{name} {index + 1:02d}"

    def set_enabled(self, enabled, frontline):
        if self.read_only_reason:
            raise ValidationError(self.read_only_reason)
        if self.enabled == enabled:
            return
        self.enabled = enabled
        self._automatic = _doc_new_sentinel
        if enabled and self._script is None:
            self._script = {"pos": {}, "action": {}}
            self.resize_team(frontline)

    def write_into(self, output):
        value = self._script if self.enabled else self._automatic
        if value is _doc_new_sentinel:
            output.pop("fight", None)
        else:
            output["fight"] = value

    def positions(self):
        positions = self._script["pos"]
        return {int(key): tuple(positions[key]) for key in sorted(positions, key=int)}

    def resize_team(self, frontline):
        if self._script is None or self.read_only_reason:
            return
        stored = self._script["pos"]
        for key in list(stored):
            if int(key) > frontline:
                del stored[key]
        occupied = set(map(tuple, stored.values()))
        x0 = min((x for x, _ in occupied), default=0)
        y0 = min((y for _, y in occupied), default=0)
        available = ((x0 + x, y0 + y) for y in range(2) for x in range(2)
                     if (x0 + x, y0 + y) not in occupied)
        for slot in range(len(stored) + 1, frontline + 1):
            stored[str(slot)] = list(next(available))

    def _require_editable(self):
        if self.read_only_reason or not self.enabled:
            raise ValidationError(self.read_only_reason or self._t('请先切换到自定义作战。'))

    def set_formation(self, positions):
        self._require_editable()
        if set(positions) != set(self.positions()) or not positions:
            raise ValidationError(self._t('站位必须覆盖当前首发槽位。'))
        if (any(not isinstance(p, (list, tuple)) or len(p) != 2 or any(type(n) is not int for n in p)
                for p in positions.values()) or len(set(map(tuple, positions.values()))) != len(positions)):
            raise ValidationError(self._t('每名首发角色需要独占一个格子。'))
        x0, y0 = positions[1]
        relative = {str(n): [x - x0, y - y0] for n, (x, y) in positions.items()}
        changed = relative != self._script["pos"]
        if changed:
            self._script["pos"] = relative
        return changed

    def _write_turn_order(self, phase):
        actions = self._script["action"]
        table = actions if phase == "opening" else actions.setdefault("loop", {})
        for key in list(table):
            if key.isdigit():
                del table[key]
        table.update((str(i), turn) for i, turn in enumerate(self.turns[phase]))
        if phase == "loop" and not table:
            del actions["loop"]

    def add_turn(self, phase, slot):
        self._require_editable()
        self._check_actor(slot)
        self.turns[phase].append({"char": slot, "action": ["S"]})
        self._write_turn_order(phase)
        return len(self.turns[phase]) - 1

    def remove_turn(self, phase, index):
        self._require_editable()
        del self.turns[phase][index]
        self._write_turn_order(phase)

    def move_turn(self, phase, index, target):
        self._require_editable()
        turns = self.turns[phase]
        if not 0 <= target < len(turns):
            raise IndexError(target)
        turns.insert(target, turns.pop(index))
        self._write_turn_order(phase)

    def _check_actor(self, slot):
        if type(slot) is not int or str(slot) not in self._script["pos"]:
            raise ValidationError(self._t('请选择首发槽位中的行动角色。'))

    def set_actor(self, phase, index, slot):
        self._require_editable()
        self._check_actor(slot)
        self.turns[phase][index]["char"] = slot

    def add_step(self, phase, index, step):
        self._require_editable()
        if step not in _MOVES:
            raise ValueError(step)
        self.turns[phase][index]["action"].append(step)

    def remove_step(self, phase, index, step_index):
        self._require_editable()
        del self.turns[phase][index]["action"][step_index]

    def _turn_error(self, phase, index, turn):
        if str(turn["char"]) not in self._script["pos"]:
            return self._t('{p0} 的 {p1} 号位已空，请改选角色。', p0=self.turn_label(phase, index), p1=turn["char"])
        if not turn["action"]:
            return self._t('{p0} 还没有动作。', p0=self.turn_label(phase, index))
        return ""

    def error(self):
        if not self.enabled or self.read_only_reason:
            return ""
        if not any(self.turns.values()):
            return self._t('自定义作战至少需要一个开场或循环回合。')
        for phase, turns in self.turns.items():
            for index, turn in enumerate(turns):
                if issue := self._turn_error(phase, index, turn):
                    return issue
        return ""

    def save_error(self):
        issue = self.error()
        if issue and self._script == self._imported_incomplete:
            return ""
        return issue

    def preview(self, phase, index):
        """Replay up to the selected turn inclusive, visiting the loop at most once."""
        self._require_editable()
        positions = self.positions()
        last = None
        for stage, turns in self.turns.items():
            for i, turn in enumerate(turns):
                if stage == phase and i > index:
                    break
                if issue := self._turn_error(stage, i, turn):
                    return positions, last, issue
                slot = int(turn["char"])
                for step in turn["action"]:
                    x, y = positions[slot]
                    dx, dy = _MOVES[step]
                    _place_slot(positions, slot, (x + dx, y + dy))
                last = (stage, i)
            if stage == phase:
                break
        return positions, last, ""


class ConfigDocument:
    """Keep a continuous team in six slots without changing the combat schema."""
    def __init__(self, data=_doc_new_sentinel, translate=None):
        self._t = translate or _plain_text
        if data is _doc_new_sentinel:
            data = {"team": {}}
        self._raw = copy.deepcopy(data)
        self.source_path = None
        self.slots = [None] * 6
        self.support_slot = None
        self._slot_keys = {}
        self._roles_changed = False
        errors = self._schema_errors()
        if errors:
            raise ValidationError(errors)
        team = self._raw["team"]
        if "LEADER" in team:
            self.slots[0] = copy.deepcopy(team["LEADER"])
            self._slot_keys[1] = "LEADER"
        slot = 1
        for key, value in team.items():
            if key in ("LEADER", "community"):
                continue
            slot += 1
            if slot > 6:
                raise ValidationError(self._t('队伍条目顺序超出六个槽位，无法安全编辑。'))
            self.slots[slot - 1] = copy.deepcopy(value)
            self._slot_keys[slot] = key
            if key == "SUPPORT":
                self.support_slot = slot
        self.combat = CombatPlan(self._raw.get("fight", _doc_new_sentinel), min(4, self.member_count), self._t)

    @classmethod
    def new(cls, translate=None):
        return cls(translate=translate)

    @classmethod
    def load(cls, path, translate=None):
        _t = translate or _plain_text
        path = Path(path)
        try:
            def invalid_constant(value):
                raise ValidationError(_t('JSON 包含非法数值：{p0}', p0=value))
            data = json.loads(
                path.read_text(encoding="utf-8-sig"),
                object_pairs_hook=lambda pairs: _doc_pairs(pairs, translate=_t),
                parse_constant=invalid_constant,
            )
            document = cls(data, translate=_t)
        except ValidationError:
            raise
        except (OSError, UnicodeError, ValueError, RecursionError) as exc:
            raise ValidationError(_t('无法读取配置文件：{p0}', p0=exc)) from exc
        document.source_path = path
        return document

    @staticmethod
    def _character_errors(character, label, support=False, translate=None):
        _t = translate or _plain_text
        if not isinstance(character, dict):
            return [_t('{p0} 必须是角色对象。', p0=label)]
        errors = []
        if not isinstance(character.get("name"), str) or not character["name"].strip():
            errors.append(_t('{p0} 缺少非空文字角色名称。', p0=label))
        has_id, has_element = "id" in character, "element" in character
        if has_id and not _doc_valid_id(character["id"]):
            errors.append(_t('{p0} 的卡面编号必须是正整数或正整数字符串。', p0=label))
        if has_element and (not isinstance(character["element"], str)
                            or not character["element"].strip()):
            errors.append(_t('{p0} 的低星属性必须是非空文字。', p0=label))
        if has_id and has_element:
            errors.append(_t('{p0} 的低星属性与卡面编号不能同时设置。', p0=label))
        elif not has_id and not has_element:
            errors.append(_t('{p0} 缺少卡面编号或低星属性。', p0=label))
        if support and (has_element or not has_id):
            errors.append(_t('{p0} 不支持低星角色，请选择带卡面编号的助战。', p0=label))
        if "AR" in character and character["AR"] is not None and not isinstance(character["AR"], str):
            errors.append(_t('{p0} 的 AR 必须为文字名称或 null。', p0=label))
        return errors

    def _schema_errors(self):
        if not isinstance(self._raw, dict):
            return [self._t('配置顶层必须是 JSON 对象。')]
        team = self._raw.get("team")
        if not isinstance(team, dict):
            return [self._t('team 必须是 JSON 对象。')]
        errors = []
        for key, value in team.items():
            if key == "community":
                continue
            if not _doc_role(key):
                errors.append(self._t('team 包含无法安全编辑的成员键 {p0!r}；仅支持 LEADER、SUPPORT、2–6 和 community。', p0=key))
                continue
            errors.extend(self._character_errors(value, self._t('队伍 {p0}', p0=key),
                                                 key == "SUPPORT", translate=self._t))
        if any(_doc_role(key) and key != "LEADER" for key in team) and "LEADER" not in team:
            errors.append(self._t('已有队员的配置缺少 LEADER，无法保持运行时槽位含义。'))
        if sum(_doc_role(key) for key in team) > 6:
            errors.append(self._t('队伍最多只能包含六名角色。'))
        return errors

    @property
    def member_count(self):
        return sum(character is not None for character in self.slots)

    @property
    def has_scripted_combat(self):
        return self.combat.enabled

    def _check_slot(self, slot):
        if not isinstance(slot, int) or isinstance(slot, bool) or not 1 <= slot <= 6:
            raise ValidationError(self._t('角色槽位必须是 1–6。'))

    def _check_contiguous(self):
        if len(self.slots) != 6:
            raise ValidationError(self._t('队伍必须包含六个槽位。'))
        count = self.member_count
        if any(value is None for value in self.slots[:count]):
            raise ValidationError(self._t('已选队员之间不能留空槽位。'))
        if self.support_slot is not None:
            self._check_slot(self.support_slot)
            if self.support_slot == 1 or self.support_slot > count:
                raise ValidationError(self._t('助战必须是已选队员中的 2–6 号角色。'))

    def get_slot(self, slot):
        self._check_slot(slot)
        return self.slots[slot - 1]

    def support_extra_fields(self, slot=None):
        """Return the fields a new support identity would discard."""
        if slot is None:
            slot = self.support_slot
        if slot is None:
            return {}
        character = self.get_slot(slot)
        return copy.deepcopy({
            key: value for key, value in (character or {}).items()
            if key not in ("name", "id", "AR")
        })

    @property
    def community(self):
        return self._raw["team"].get("community")

    def set_community(self, key):
        if key is None:
            self._raw["team"].pop("community", None)
        elif isinstance(key, str) and key.strip():
            self._raw["team"]["community"] = key
        else:
            raise ValidationError(self._t('公会名称必须是非空文字。'))

    def set_support_filters(self, edits):
        if self.support_slot is None:
            raise ValidationError(self._t('请先指定助战槽位。'))
        slot = self.support_slot - 1
        self.slots[slot] = _updated_support(self.slots[slot], edits, self._t)

    def set_character(self, slot, name, variant_id=None, element=None):
        self._check_slot(slot)
        self._check_contiguous()
        if name is None or (isinstance(name, str) and not name.strip()):
            self.remove_character(slot)
            return
        if not isinstance(name, str):
            raise ValidationError(self._t('角色名称必须是文字。'))
        if slot > self.member_count + 1:
            raise ValidationError(self._t('请按顺序添加角色，已选队员之间不能留空槽位。'))
        if element is not None and variant_id is not None:
            raise ValidationError(self._t('低星属性与高星卡面编号不能同时设置。'))
        identity = {"name": name.strip()}
        if element is not None:
            identity["element"] = element
        elif variant_id is not None:
            if not _doc_valid_id(variant_id):
                raise ValidationError(self._t('卡面编号必须是正整数或正整数字符串。'))
            try:
                identity["id"] = int(variant_id)
            except ValueError as exc:
                raise ValidationError(self._t('卡面编号超出可编辑范围。')) from exc
        errors = self._character_errors(identity, self._t('第 {p0} 槽位', p0=slot),
                                        slot == self.support_slot, translate=self._t)
        if errors:
            raise ValidationError(errors)
        previous = self.slots[slot - 1]
        if slot == self.support_slot:
            if (previous["name"] == identity["name"]
                    and str(previous["id"]).lstrip("0") == str(identity["id"]).lstrip("0")):
                return
            character = identity
            if "AR" in previous:
                character["AR"] = previous["AR"]
        else:
            character = copy.deepcopy(previous or {})
            character.pop("id", None)
            character.pop("element", None)
            character.update(identity)
        slots = list(self.slots)
        slots[slot - 1] = character
        self.slots = slots
        if previous is None:
            self._roles_changed = True
            self.combat.resize_team(min(4, self.member_count))

    def set_ar(self, slot, key):
        self._check_slot(slot)
        if self.slots[slot - 1] is None:
            raise ValidationError(self._t('请先为该槽位选择角色，再设置 AR。'))
        if key is not None and not isinstance(key, str):
            raise ValidationError(self._t('AR 名称必须是文字或 null。'))
        character = copy.deepcopy(self.slots[slot - 1])
        if slot == self.support_slot and not key:
            character.pop("AR", None)
        else:
            character["AR"] = key or None
        slots = list(self.slots)
        slots[slot - 1] = character
        self.slots = slots

    def set_support_slot(self, n):
        self._check_contiguous()
        if n is None:
            if self.support_slot is not None:
                self.support_slot = None
                self._roles_changed = True
            return
        self._check_slot(n)
        if n == 1:
            raise ValidationError(self._t('队长不能作为助战槽位，请选择 2–6。'))
        if n > self.member_count:
            raise ValidationError(self._t('请先添加该位置的角色，再指定助战。'))
        if n == self.support_slot:
            return
        slots = list(self.slots)
        if self.support_slot is None:
            character = slots[n - 1]
            errors = self._character_errors(character, self._t('第 {p0} 槽位助战', p0=n),
                                            True, translate=self._t)
            if errors:
                raise ValidationError(errors)
            slots[n - 1] = {key: character[key] for key in ("name", "id", "AR") if key in character}
        else:
            character = slots.pop(self.support_slot - 1)
            slots.insert(n - 1, character)
        self.slots = slots
        self.support_slot = n
        self._roles_changed = True

    def reorder_slot(self, source, target):
        self._check_slot(source)
        self._check_slot(target)
        self._check_contiguous()
        count = self.member_count
        if source > count or target > count:
            raise ValidationError(self._t('只能在已选队员范围内调整顺序。'))
        if source == target:
            return
        members = [(character, slot == self.support_slot)
                   for slot, character in enumerate(self.slots[:count], 1)]
        members.insert(target - 1, members.pop(source - 1))
        if members[0][1]:
            raise ValidationError(self._t('助战不能移动到队长位置，请先选择其他自有角色担任队长。'))
        self.slots = [character for character, _ in members] + [None] * (6 - count)
        self.support_slot = next((slot for slot, (_, support) in enumerate(members, 1) if support), None)
        self._roles_changed = True

    def remove_character(self, slot, new_leader_slot=None):
        self._check_slot(slot)
        self._check_contiguous()
        if self.slots[slot - 1] is None:
            return
        if new_leader_slot is not None:
            self._check_slot(new_leader_slot)
            if (slot != 1 or new_leader_slot == 1 or new_leader_slot > self.member_count
                    or new_leader_slot == self.support_slot):
                raise ValidationError(self._t('请选择另一名已选自有角色担任新队长。'))
        count = self.member_count
        members = [(character, position, position == self.support_slot)
                   for position, character in enumerate(self.slots[:count], 1) if position != slot]
        if slot == 1 and members:
            if new_leader_slot is None:
                if members[0][2]:
                    raise ValidationError(self._t('删除队长后助战不能成为队长，请指定其他自有角色。'))
            else:
                index = next(i for i, (_, position, _) in enumerate(members) if position == new_leader_slot)
                members.insert(0, members.pop(index))
        self.slots = [character for character, _, _ in members] + [None] * (6 - len(members))
        self.support_slot = next((position for position, (_, _, support) in enumerate(members, 1)
                                  if support), None)
        self._roles_changed = True
        self.combat.resize_team(min(4, self.member_count))

    def _team_dict(self):
        original = self._raw["team"]
        if not self._roles_changed:
            team = copy.deepcopy(original)
            for slot, key in self._slot_keys.items():
                team[key] = copy.deepcopy(self.slots[slot - 1])
            return team
        team = {}
        for slot, character in enumerate(self.slots, 1):
            if character is not None:
                key = "LEADER" if slot == 1 else "SUPPORT" if slot == self.support_slot else str(slot)
                team[key] = copy.deepcopy(character)
        if "community" in original:
            team["community"] = copy.deepcopy(original["community"])
        return team

    def to_dict(self):
        output = dict(self._raw)
        self.combat.write_into(output)
        output["team"] = self._team_dict()
        return copy.deepcopy(output)

    def validate(self):
        errors = []
        if len(self.slots) != 6:
            return [self._t('队伍必须包含六个槽位。')]
        try:
            self._check_contiguous()
        except ValidationError as exc:
            errors.extend(exc.errors)
        count = self.member_count
        if not 2 <= count <= 6:
            errors.append(self._t('保存时队伍必须包含连续的 2–6 名角色。'))
        if self.slots[0] is None:
            errors.append(self._t('请为队长选择角色。'))
        if (not isinstance(self.support_slot, int) or isinstance(self.support_slot, bool)
                or not 2 <= self.support_slot <= count):
            errors.append(self._t('保存时必须指定唯一助战，位置为已选队员中的 2–6 号。'))
        for slot, character in enumerate(self.slots, 1):
            if character is not None:
                errors.extend(self._character_errors(character, self._t('第 {p0} 槽位', p0=slot),
                                                     slot == self.support_slot, translate=self._t))
        if issue := self.combat.save_error():
            errors.append(issue)
        return errors

    @staticmethod
    def _scoped_path(path, config_root=None, translate=None):
        _t = translate or _plain_text
        destination = Path(path).absolute()
        if destination.suffix.lower() != ".json":
            raise ValidationError(_t('配置文件名必须以 .json 结尾。'))
        parent = destination.parent.resolve(strict=True)
        if not parent.is_dir():
            raise ValidationError(_t('配置所在目录不存在。'))
        destination = parent / destination.name
        root = Path(config_root).resolve(strict=True) if config_root is not None else parent
        if not root.is_dir():
            raise ValidationError(_t('配置根目录不存在。'))
        try:
            parent.relative_to(root)
        except ValueError as exc:
            raise ValidationError(_t('配置文件必须保存在当前 auto_combat 目录内。')) from exc
        _doc_check_links(Path(path).absolute(), config_root if config_root is not None else parent,
                         translate=_t)
        return destination

    @staticmethod
    def _destination(path, config_root=None, exclude=None, translate=None):
        _t = translate or _plain_text
        destination = ConfigDocument._scoped_path(path, config_root, translate=_t)
        root = Path(config_root).resolve(strict=True) if config_root is not None else destination.parent
        excluded = destination if exclude is None else Path(exclude).absolute()
        excluded = excluded.parent.resolve(strict=True) / excluded.name

        def walk_error(error):
            raise error

        for directory, _, names in os.walk(root, onerror=walk_error):
            for name in names:
                if name.casefold() == destination.name.casefold():
                    other = Path(directory) / name
                    if not _doc_same_path(other, excluded):
                        raise ValidationError(_t('配置目录内已有同名文件：{p0}。请使用全目录唯一的文件名。', p0=other))
        return destination

    def save(self, path, config_root=None):
        errors = self.validate()
        if errors:
            raise ValidationError(errors)
        temporary = None
        try:
            destination = self._destination(path, config_root, translate=self._t)
            text = json.dumps(self.to_dict(), ensure_ascii=False, indent=4, allow_nan=False) + "\n"
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n", dir=destination.parent,
                prefix=".mah-config-", suffix=".tmp", delete=False,
            ) as stream:
                temporary = stream.name
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        except ValidationError:
            raise
        except (OSError, TypeError, ValueError, RecursionError) as exc:
            raise ValidationError(self._t('配置保存失败，原文件未改动：{p0}', p0=exc)) from exc
        finally:
            if temporary and os.path.exists(temporary):
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
        self.source_path = destination

    def rename(self, path, config_root=None):
        """Rename a saved file in place, never overwriting a different file."""
        if self.source_path is None:
            raise ValidationError(self._t('请先保存配置，再重命名文件。'))
        try:
            source = Path(self.source_path).absolute()
            _doc_check_links(source, config_root if config_root is not None else source.parent,
                             translate=self._t)
            source = source.parent.resolve(strict=True) / source.name
            if not source.is_file():
                raise ValidationError(self._t('原配置文件不存在，无法重命名。'))
            destination = self._destination(path, config_root, exclude=source, translate=self._t)
            if source.parent != destination.parent:
                raise ValidationError(self._t('重命名只能在原文件所在文件夹内进行。'))
            if source.name == destination.name:
                return
            if os.path.lexists(destination):
                same_case_name = source.name.casefold() == destination.name.casefold()
                if not (same_case_name and os.path.samefile(source, destination)):
                    raise ValidationError(self._t('目标文件名已存在，请换一个名称。'))
            if os.name == "nt":
                os.rename(source, destination)
            else:
                os.link(source, destination, follow_symlinks=False)
                try:
                    os.unlink(source)
                except OSError:
                    os.unlink(destination)
                    raise
        except ValidationError:
            raise
        except (OSError, TypeError, ValueError) as exc:
            raise ValidationError(self._t('重命名失败，原文件未改动：{p0}', p0=exc)) from exc
        self.source_path = destination


class CatalogError(ValueError):
    """The active resource bundle does not contain usable MAH indexes."""


class CharacterOption:
    def __init__(self, name, variant_id, element, rarity, weapon, image_path, *, indexed=True):
        self.name = name
        self.variant_id = variant_id
        self.element = element
        self.rarity = rarity
        self.weapon = weapon
        self.image_path = image_path
        self.indexed = indexed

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


class AROption:
    def __init__(self, key, jp_name="", image_path=None, *, indexed=True):
        self.key = key
        self.jp_name = jp_name
        self.image_path = image_path
        self.indexed = indexed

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


def _catalog_read_index(path, translate=None):
    _t = translate or _plain_text
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise CatalogError(_t('缺少必需的资源索引：{p0}（{p1}）', p0=path.name, p1=path.parent)) from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CatalogError(_t('无法读取资源索引 {p0}：{p1}', p0=path.name, p1=exc)) from exc
    if not isinstance(data, dict):
        raise CatalogError(_t('资源索引 {p0} 格式错误：顶层必须是 JSON 对象。', p0=path.name))
    return data


def _catalog_first_image(folder):
    suffixes = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    try:
        paths = sorted(folder.iterdir(), key=lambda path: (
            path.suffix.lower() != '.png', path.name.casefold()))
        return next((path for path in paths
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
        starts = [i for i, part in enumerate(parts)
                  if part == category and i > 0 and parts[i - 1].lower() == "image"]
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
                image = _catalog_first_image(folder / "default") or _catalog_first_image(folder)
                if image is not None and image.resolve().is_relative_to(root):
                    return image
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def _catalog_communities(index_dir, image_root, translate):
    communities = {}
    ui_file = index_dir / "ui.json"
    if ui_file.is_file() and ui_file.resolve().is_relative_to(index_dir.resolve()):
        try:
            entries = _catalog_read_index(ui_file, translate).get("community", {})
        except CatalogError:
            entries = {}  # Older packs can still supply conventionally named templates.
        if isinstance(entries, dict):
            communities = {key: _catalog_image_path(path, image_root, "fight")
                           for key, path in entries.items() if key and key != "empty"}
    folder = image_root / "fight" / "community"
    if folder.is_dir() and folder.resolve().is_relative_to(image_root.resolve()):
        for path in folder.glob("community_*.png"):
            key = path.stem.removeprefix("community_")
            if key and key != "empty" and not communities.get(key):
                image = _catalog_image_path(path.relative_to(image_root), image_root, "fight")
                if image:
                    communities[key] = image
    return dict(sorted(communities.items(), key=lambda item: item[0].casefold()))


class ResourceCatalog:
    def __init__(self, root, characters, ars, communities=None):
        self.root = root
        self.characters = characters
        self.ars = ars
        self.communities = {} if communities is None else communities

    @classmethod
    def from_root(cls, path, translate=None):
        _t = translate or _plain_text
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            raise CatalogError(_t('资源目录不存在或不是文件夹：{p0}', p0=root))
        direct_image = root / "base" / "image" if (root / "base").is_dir() else root / "image"
        bundle_image = root / "resource" / "base" / "image"
        layouts = [
            (root / "resource" / "index", bundle_image),
            (root / "index", bundle_image if bundle_image.is_dir() else direct_image),
            (root / "assets" / "resource" / "index", root / "assets" / "resource" / "base" / "image"),
            (root / "assets" / "index", root / "assets" / "resource" / "base" / "image"),
        ]
        required = ("characters.json", "ar.json")
        layout = next(((index, image) for index, image in layouts
                       if all((index / name).is_file() for name in required)), None)
        if layout is None:
            index_dir = next((index for index, _ in layouts if index.is_dir()), root / "index")
            missing = [name for name in required if not (index_dir / name).is_file()]
            raise CatalogError(_t('缺少必需的资源索引：{p0}（{p1}）。请检查当前资源包。', p0='、'.join(missing), p1=index_dir))
        index_dir, image_root = layout
        high = _catalog_read_index(index_dir / "characters.json", translate=_t)
        ar_data = _catalog_read_index(index_dir / "ar.json", translate=_t)
        low_path = index_dir / "characters_lowstar.json"
        low = _catalog_read_index(low_path, translate=_t) if low_path.is_file() else {}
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
        ars = [AROption(key, str(info.get("jp_rawname") or ""),
                        _catalog_image_path(info.get("path"), image_root, "ar"))
               for key, info in ar_data.items() if isinstance(info, dict)]
        ars.sort(key=lambda option: option.key.casefold())
        return cls(root, characters, ars, _catalog_communities(index_dir, image_root, _t))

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


def active_bundle_root(context):
    """Resolve only the host's selected bundle; never guess a neighbouring game."""
    try:
        service = context.service_coordinator.config_service
        info = service.get_bundle_info_for_config(service.get_current_config())
        if not info or not isinstance(info.get('path'), str) or not info['path'].strip():
            return None
        root = Path(info['path']).expanduser().resolve()
        return root if root.is_dir() else None
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return None


def default_config_dir(context=None):
    root = active_bundle_root(context) if context is not None else None
    if root is None:
        return None
    # The source checkout launches ../agent/main.py from assets/interface.json.
    # Installed bundles launch their agent inside the selected bundle instead.
    interface = root / 'interface.json'
    if root.name.casefold() == 'assets' and interface.is_file():
        try:
            manifest = json.loads(interface.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            return None
        agent = manifest.get('agent') if isinstance(manifest, dict) else None
        args = agent.get('child_args') if isinstance(agent, dict) else None
        if isinstance(args, list) and any(
                isinstance(arg, str) and Path(arg).as_posix() == '../agent/main.py' for arg in args):
            if not (root.parent / 'agent/main.py').is_file():
                return None
            root = root.parent
    return root / 'data' / 'auto_combat'


def discover_config_files(directory):
    if directory is None:
        return []
    root = Path(directory).resolve()
    if not root.is_dir():
        return []
    paths = []

    def walk_error(error):
        raise error

    for folder, subfolders, names in os.walk(root, onerror=walk_error):
        subfolders[:] = [name for name in subfolders
                         if not (Path(folder) / name).is_symlink()
                         and not getattr(Path(folder) / name, 'is_junction', lambda: False)()]
        paths.extend(path for name in names if (path := Path(folder) / name).suffix.lower() == '.json'
                     and path.is_file() and not path.is_symlink())
    return sorted(paths, key=lambda path: path.relative_to(root).as_posix().casefold())


_PLUGIN_I18N = {
    "zh_tw": {
        "JSON 中存在重复字段：{p0}": "JSON 中有重複欄位：{p0}",
        "不能保存或重命名链接文件，请选择普通 JSON 文件。": "無法儲存或重新命名連結檔案，請選擇一般 JSON 檔案。",
        "不能通过配置目录中的链接文件夹写入文件，请选择实际文件夹。": "無法透過配置目錄中的連結資料夾寫入檔案，請選擇實際資料夾。",
        "队伍条目顺序超出六个槽位，无法安全编辑。": "隊伍項目順序超出六個槽位，無法安全編輯。",
        "JSON 包含非法数值：{p0}": "JSON 包含無效數值：{p0}",
        "无法读取配置文件：{p0}": "無法讀取配置檔案：{p0}",
        "{p0} 必须是角色对象。": "{p0} 必須是角色物件。",
        "{p0} 缺少非空文字角色名称。": "{p0} 缺少非空的文字角色名稱。",
        "{p0} 的卡面编号必须是正整数或正整数字符串。": "{p0} 的卡面編號必須是正整數或正整數字串。",
        "{p0} 的低星属性必须是非空文字。": "{p0} 的低星屬性必須是非空文字。",
        "{p0} 的低星属性与卡面编号不能同时设置。": "{p0} 的低星屬性與卡面編號不能同時設定。",
        "{p0} 缺少卡面编号或低星属性。": "{p0} 缺少卡面編號或低星屬性。",
        "{p0} 不支持低星角色，请选择带卡面编号的助战。": "{p0} 不支援低星角色，請選擇有卡面編號的助戰。",
        "{p0} 的 AR 必须为文字名称或 null。": "{p0} 的 AR 必須是文字名稱或 null。",
        "配置顶层必须是 JSON 对象。": "配置最上層必須是 JSON 物件。",
        "team 必须是 JSON 对象。": "team 必須是 JSON 物件。",
        "team 包含无法安全编辑的成员键 {p0!r}；仅支持 LEADER、SUPPORT、2–6 和 community。": "team 包含無法安全編輯的成員鍵 {p0!r}；僅支援 LEADER、SUPPORT、2–6 和 community。",
        "队伍 {p0}": "隊伍 {p0}",
        "已有队员的配置缺少 LEADER，无法保持运行时槽位含义。": "已有隊員的配置缺少 LEADER，無法維持執行時的槽位含義。",
        "队伍最多只能包含六名角色。": "隊伍最多只能包含六名角色。",
        "角色槽位必须是 1–6。": "角色槽位必須是 1–6。",
        "队伍必须包含六个槽位。": "隊伍必須包含六個槽位。",
        "已选队员之间不能留空槽位。": "已選隊員之間不能有空槽位。",
        "助战必须是已选队员中的 2–6 号角色。": "助戰必須是已選隊員中的 2–6 號角色。",
        "角色名称必须是文字。": "角色名稱必須是文字。",
        "请按顺序添加角色，已选队员之间不能留空槽位。": "請依序新增角色，已選隊員之間不能有空槽位。",
        "低星属性与高星卡面编号不能同时设置。": "低星屬性與高星卡面編號不能同時設定。",
        "卡面编号必须是正整数或正整数字符串。": "卡面編號必須是正整數或正整數字串。",
        "卡面编号超出可编辑范围。": "卡面編號超出可編輯範圍。",
        "第 {p0} 槽位": "第 {p0} 槽位",
        "请先为该槽位选择角色，再设置 AR。": "請先為此槽位選擇角色，再設定 AR。",
        "AR 名称必须是文字或 null。": "AR 名稱必須是文字或 null。",
        "队长不能作为助战槽位，请选择 2–6。": "隊長不能作為助戰槽位，請選擇 2–6。",
        "请先添加该位置的角色，再指定助战。": "請先新增此位置的角色，再指定助戰。",
        "第 {p0} 槽位助战": "第 {p0} 槽位助戰",
        "只能在已选队员范围内调整顺序。": "只能在已選隊員範圍內調整順序。",
        "助战不能移动到队长位置，请先选择其他自有角色担任队长。": "助戰不能移至隊長位置，請先選擇其他自有角色擔任隊長。",
        "请选择另一名已选自有角色担任新队长。": "請選擇另一名已選自有角色擔任新隊長。",
        "删除队长后助战不能成为队长，请指定其他自有角色。": "刪除隊長後，助戰不能成為隊長，請指定其他自有角色。",
        "保存时队伍必须包含连续的 2–6 名角色。": "儲存時，隊伍必須包含連續的 2–6 名角色。",
        "请为队长选择角色。": "請為隊長選擇角色。",
        "保存时必须指定唯一助战，位置为已选队员中的 2–6 号。": "儲存時必須指定唯一助戰，位置為已選隊員中的 2–6 號。",
        "配置文件名必须以 .json 结尾。": "配置檔案名稱必須以 .json 結尾。",
        "配置所在目录不存在。": "配置所在目錄不存在。",
        "配置根目录不存在。": "配置根目錄不存在。",
        "配置文件必须保存在当前 auto_combat 目录内。": "配置檔案必須儲存在目前的 auto_combat 目錄內。",
        "配置目录内已有同名文件：{p0}。请使用全目录唯一的文件名。": "配置目錄內已有同名檔案：{p0}。請使用整個目錄中唯一的檔案名稱。",
        "配置保存失败，原文件未改动：{p0}": "配置儲存失敗，原檔案未變更：{p0}",
        "请先保存配置，再重命名文件。": "請先儲存配置，再重新命名檔案。",
        "原配置文件不存在，无法重命名。": "原配置檔案不存在，無法重新命名。",
        "重命名只能在原文件所在文件夹内进行。": "只能在原檔案所在資料夾內重新命名。",
        "目标文件名已存在，请换一个名称。": "目標檔案名稱已存在，請換一個名稱。",
        "重命名失败，原文件未改动：{p0}": "重新命名失敗，原檔案未變更：{p0}",
        "缺少必需的资源索引：{p0}（{p1}）": "缺少必要的資源索引：{p0}（{p1}）",
        "无法读取资源索引 {p0}：{p1}": "無法讀取資源索引 {p0}：{p1}",
        "资源索引 {p0} 格式错误：顶层必须是 JSON 对象。": "資源索引 {p0} 格式錯誤：最上層必須是 JSON 物件。",
        "资源目录不存在或不是文件夹：{p0}": "資源目錄不存在或不是資料夾：{p0}",
        "缺少必需的资源索引：{p0}（{p1}）。请检查当前资源包。": "缺少必要的資源索引：{p0}（{p1}）。請檢查目前的資源包。",
        "配置编辑器": "配置編輯器",
        "新建": "新增",
        "导入": "匯入",
        "保存": "儲存",
        "另存为": "另存新檔",
        "重命名": "重新命名",
        "保存当前配置（Ctrl+S）": "儲存目前配置（Ctrl+S）",
        "筛选配置名称": "篩選配置名稱",
        "选择配置文件（包含子文件夹）": "選擇配置檔案（含子資料夾）",
        "刷新配置列表": "重新整理配置清單",
        "进入页面后加载当前资源包。": "進入頁面後載入目前的資源包。",
        "队伍配置": "隊伍配置",
        "助战槽位": "助戰槽位",
        "上移一位": "上移一位",
        "下移一位": "下移一位",
        "删除成员": "刪除成員",
        "前 4 位首发，5–6 位候补。使用右侧上下按钮调整顺序；助战不能排在第一位。": "前 4 位首發，5–6 位候補。使用右側上下按鈕調整順序；助戰不能排在第一位。",
        "输入英文名筛选角色": "輸入英文名稱篩選角色",
        "输入英文名筛选 AR": "輸入英文名稱篩選 AR",
        "选择角色卡面，可按英文名搜索。": "選擇角色卡面，可依英文名稱搜尋。",
        "未指定 AR 时，跳过自有角色的 AR 装备设置。": "未指定 AR 時，跳過自有角色的 AR 裝備設定。",
        "未指定 AR": "未選擇 AR",
        "{p0} 个结果": "{p0} 個結果",
        "没有匹配结果，请修改关键词。": "沒有相符結果，請修改關鍵字。",
        "当前资源：{p0} 个角色卡面，{p1} 张 AR": "目前資源：{p0} 個角色卡面，{p1} 張 AR",
        "当前资源包没有可用的角色索引。已有配置内容会保留。": "目前的資源包沒有可用的角色索引。既有配置內容會保留。",
        "未选择": "未選擇",
        "队长": "隊長",
        "助战·候补": "助戰·候補",
        "助战": "助戰",
        "候补": "候補",
        "队员": "隊員",
        "选择角色": "選擇角色",
        "选择角色，可按英文名筛选。": "選擇角色，可依英文名稱篩選。",
        "[索引缺失] {p0}": "[索引缺失] {p0}",
        "新配置名称": "新設定名稱",
        "新配置（尚未保存）": "新配置（尚未儲存）",
        "● 未保存修改 ·": "● 未儲存變更 ·",
        "尚未绑定资源包": "尚未綁定資源包",
        "当前助战接口不支持低星角色，请选择带卡面编号的角色。": "目前的助戰介面不支援低星角色，請選擇有卡面編號的角色。",
        "当前助战接口不支持低星角色。": "目前的助戰介面不支援低星角色。",
        "指定助战": "指定助戰",
        "取消": "取消",
        "无法删除队长": "無法刪除隊長",
        "队伍中没有其他自有角色，请先添加一名自有角色。": "隊伍中沒有其他自有角色，請先新增一名自有角色。",
        "选择新队长": "選擇新隊長",
        "删除原队长前，请从其余自有角色中选择新队长。编号为调整前的队伍编号。": "刪除原隊長前，請從其餘自有角色中選擇新隊長。編號為調整前的隊伍編號。",
        "原第 {p0} 位 · {p1}": "原第 {p0} 位 · {p1}",
        "确定并删除原队长": "確定並刪除原隊長",
        "更换助战": "更換助戰",
        "此操作将清除原成员的以下附加条件：": "此操作將清除原成員的以下附加條件：",
        "是否继续？": "是否繼續？",
        "清除条件并继续": "清除條件並繼續",
        "战斗脚本提醒": "戰鬥腳本提醒",
        "仍然打开": "仍然開啟",
        "仍然保存": "仍然儲存",
        "知道了": "知道了",
        "尚有未保存修改": "尚有未儲存變更",
        "是否先保存当前配置？": "是否先儲存目前配置？",
        "放弃修改": "捨棄變更",
        "当前资源包不可用，无法读写编队配置。": "目前的資源包不可用，無法讀寫編隊配置。",
        "资源包已切换。请切回原资源包保存，或放弃修改后打开当前资源包的配置。": "資源包已切換。請切回原資源包儲存，或捨棄變更後開啟目前資源包的配置。",
        "请先切回原资源包，或放弃修改后打开当前资源包的配置。": "請先切回原資源包，或捨棄變更後開啟目前資源包的配置。",
        "当前没有可用的资源包。": "目前沒有可用的資源包。",
        "确认期间资源包或当前配置已变化，已取消本次操作，请重新选择。": "確認期間，資源包或目前配置已變更，已取消本次操作，請重新選擇。",
        "无法读取配置列表：{p0}": "無法讀取配置清單：{p0}",
        "配置目录：{p0}": "配置目錄：{p0}",
        "当前资源包不可用": "目前資源包不可用",
        "无法打开配置": "無法開啟配置",
        "已打开配置。": "已開啟配置。",
        "此配置尚未指定助战，请选择助战槽位后保存。": "此配置尚未指定助戰，請選擇助戰槽位後儲存。",
        "已保存：{p0}": "已儲存：{p0}",
        "已重命名：{p0}": "已重新命名：{p0}",
        "打开编队配置": "開啟編隊配置",
        "无法保存": "無法儲存",
        "另存编队配置": "另存編隊配置",
        "重命名配置": "重新命名配置",
        "这里只填写文件名；如需更换子文件夹，请使用另存为。": "此處只填寫檔案名稱；如需更換子資料夾，請使用另存新檔。",
        "无法重命名": "無法重新命名",
        "资源包已切换，当前未保存的编辑内容仍保留。请切回原资源包保存，或新建／打开配置并放弃这些修改。": "資源包已切換，目前未儲存的編輯內容仍保留。請切回原資源包儲存，或新增／開啟配置並捨棄這些變更。",
        "作战": "作戰",
        "官方自动": "遊戲自動戰鬥",
        "自定义作战": "自訂作戰",
        "开场": "開場",
        "循环": "循環",
        "站位预览": "站位預覽",
        "初始站位": "初始站位",
        "编辑初始站位": "編輯初始站位",
        "网格尺寸": "網格尺寸",
        "↑ 敌方": "↑ 敵方",
        "应用": "套用",
        "回合编排": "回合編排",
        "加回合": "新增回合",
        "行动角色": "行動角色",
        "回合前移": "回合前移",
        "回合后移": "回合後移",
        "删除回合": "刪除回合",
        "动作顺序": "動作順序",
        "← 左": "← 左",
        "↑ 上": "↑ 上",
        "· 原地": "· 原地",
        "↓ 下": "↓ 下",
        "→ 右": "→ 右",
        "空槽": "空槽",
        "开场 {p0} 回合 · 循环 {p1} 回合": "開場 {p0} 回合 · 循環 {p1} 回合",
        "{p0} 执行后 · {p1} 号位 {p2}": "{p0} 執行後 · {p1} 號位 {p2}",
        "移除第 {p0} 个动作": "移除第 {p0} 個動作",
        "{p0} 含有无法编辑的作战数据，原脚本会保留。": "{p0} 含有無法編輯的作戰資料，會保留原腳本。",
        "{p0} 的 {p1} 号位已空，请改选角色。": "{p0} 的 {p1} 號位已空，請改選角色。",
        "{p0} 还没有动作。": "{p0} 還沒有動作。",
        "每名首发角色需要独占一个格子。": "每名先發角色需要獨佔一個格子。",
        "站位必须覆盖当前首发槽位。": "站位必須涵蓋目前的先發槽位。",
        "请先切换到自定义作战。": "請先切換到自訂作戰。",
        "请选择首发槽位中的行动角色。": "請選擇先發槽位中的行動角色。",
        "请先把边缘的角色移入新网格，再缩小场地。": "請先將邊緣的角色移入新網格，再縮小場地。",
        "自定义作战至少需要一个开场或循环回合。": "自訂作戰至少需要一個開場或循環回合。",
        "编辑队伍、初始站位和作战回合": "編輯隊伍、初始站位和作戰回合",
        "原脚本（只读）": "原腳本（唯讀）",
        "公会": "公會",
        "未指定公会": "未指定公會",
        "公会名称必须是非空文字。": "公會名稱必須是非空文字。",
        "助战筛选": "助戰篩選",
        "请先指定助战槽位。": "請先指定助戰欄位。",
        "角色等级": "角色等級",
        "宝具等级": "寶具等級",
        "技能等级": "技能等級",
        "攻击力": "攻擊力",
        "生命值": "生命值",
        "不限": "不限",
        "选择模式": "選擇模式",
        "默认（best）": "預設（best）",
        "综合选择（best）": "綜合選擇（best）",
        "按首项选择（first）": "按首項選擇（first）",
        "原值：{p0}": "原值：{p0}",
        "已有种子筛选：{p0}": "已有種子篩選：{p0}",
        "恢复默认": "恢復預設",
        "{p0} 请填写非负整数，或留空。": "{p0} 請填寫非負整數，或留空。",
        "未知的助战筛选条件：{p0}": "未知的助戰篩選條件：{p0}",
        "助战筛选值无效：{p0}": "助戰篩選值無效：{p0}",
        "已有种子筛选。请先恢复默认，再设置常规属性。": "已有種子篩選。請先恢復預設，再設定一般屬性。",
    },
    "en_us": {
        "JSON 中存在重复字段：{p0}": "Duplicate field in JSON: {p0}",
        "不能保存或重命名链接文件，请选择普通 JSON 文件。": "Linked files cannot be saved or renamed. Select a regular JSON file.",
        "不能通过配置目录中的链接文件夹写入文件，请选择实际文件夹。": "Files cannot be written through linked folders in the config directory. Select an actual folder.",
        "队伍条目顺序超出六个槽位，无法安全编辑。": "The team entry order exceeds six slots and cannot be edited safely.",
        "JSON 包含非法数值：{p0}": "JSON contains an invalid number: {p0}",
        "无法读取配置文件：{p0}": "Cannot read config file: {p0}",
        "{p0} 必须是角色对象。": "{p0} must be a character object.",
        "{p0} 缺少非空文字角色名称。": "{p0} is missing a nonempty character name string.",
        "{p0} 的卡面编号必须是正整数或正整数字符串。": "{p0}'s form ID must be a positive integer or a string containing one.",
        "{p0} 的低星属性必须是非空文字。": "{p0}'s low-rarity attribute must be a nonempty string.",
        "{p0} 的低星属性与卡面编号不能同时设置。": "{p0}'s low-rarity attribute and form ID cannot both be set.",
        "{p0} 缺少卡面编号或低星属性。": "{p0} is missing a form ID or low-rarity attribute.",
        "{p0} 不支持低星角色，请选择带卡面编号的助战。": "{p0} does not support low-rarity characters. Select a Support with a form ID.",
        "{p0} 的 AR 必须为文字名称或 null。": "{p0}'s AR must be a name string or null.",
        "配置顶层必须是 JSON 对象。": "The config's top level must be a JSON object.",
        "team 必须是 JSON 对象。": "team must be a JSON object.",
        "team 包含无法安全编辑的成员键 {p0!r}；仅支持 LEADER、SUPPORT、2–6 和 community。": "team contains a member key {p0!r} that cannot be edited safely; only LEADER, SUPPORT, 2–6, and community are supported.",
        "队伍 {p0}": "Team {p0}",
        "已有队员的配置缺少 LEADER，无法保持运行时槽位含义。": "This config has members but no LEADER, so runtime slot assignments cannot be preserved.",
        "队伍最多只能包含六名角色。": "A team can contain at most six characters.",
        "角色槽位必须是 1–6。": "Character slots must be 1–6.",
        "队伍必须包含六个槽位。": "The team must contain six slots.",
        "已选队员之间不能留空槽位。": "There cannot be empty slots between selected members.",
        "助战必须是已选队员中的 2–6 号角色。": "Support must be a selected member in slots 2–6.",
        "角色名称必须是文字。": "The character name must be a string.",
        "请按顺序添加角色，已选队员之间不能留空槽位。": "Add characters in order, with no empty slots between selected members.",
        "低星属性与高星卡面编号不能同时设置。": "A low-rarity attribute and a high-rarity form ID cannot both be set.",
        "卡面编号必须是正整数或正整数字符串。": "The form ID must be a positive integer or a string containing one.",
        "卡面编号超出可编辑范围。": "The form ID is outside the editable range.",
        "第 {p0} 槽位": "Slot {p0}",
        "请先为该槽位选择角色，再设置 AR。": "Select a character for this slot before setting AR.",
        "AR 名称必须是文字或 null。": "The AR name must be a string or null.",
        "队长不能作为助战槽位，请选择 2–6。": "The Leader slot cannot be used for Support. Select slots 2–6.",
        "请先添加该位置的角色，再指定助战。": "Add a character to this slot before assigning Support.",
        "第 {p0} 槽位助战": "Slot {p0} Support",
        "只能在已选队员范围内调整顺序。": "Only selected members can be reordered.",
        "助战不能移动到队长位置，请先选择其他自有角色担任队长。": "Support cannot move to the Leader slot. Select another owned character as Leader first.",
        "请选择另一名已选自有角色担任新队长。": "Select another owned character already on the team as the new Leader.",
        "删除队长后助战不能成为队长，请指定其他自有角色。": "Support cannot become Leader after the Leader is removed. Assign another owned character.",
        "保存时队伍必须包含连续的 2–6 名角色。": "The team must have 2–6 characters in consecutive slots when saved.",
        "请为队长选择角色。": "Select a character as Leader.",
        "保存时必须指定唯一助战，位置为已选队员中的 2–6 号。": "Assign exactly one Support in a selected member slot from 2–6 before saving.",
        "配置文件名必须以 .json 结尾。": "The config filename must end in .json.",
        "配置所在目录不存在。": "The config directory does not exist.",
        "配置根目录不存在。": "The config root directory does not exist.",
        "配置文件必须保存在当前 auto_combat 目录内。": "Config files must be saved inside the current auto_combat directory.",
        "配置目录内已有同名文件：{p0}。请使用全目录唯一的文件名。": "A file with the same name already exists in the config directory: {p0}. Use a filename unique across the entire directory.",
        "配置保存失败，原文件未改动：{p0}": "Config save failed; the original file was not changed: {p0}",
        "请先保存配置，再重命名文件。": "Save the config before renaming the file.",
        "原配置文件不存在，无法重命名。": "The original config file does not exist and cannot be renamed.",
        "重命名只能在原文件所在文件夹内进行。": "Renaming is only allowed within the original file's folder.",
        "目标文件名已存在，请换一个名称。": "The target filename already exists. Choose another name.",
        "重命名失败，原文件未改动：{p0}": "Rename failed; the original file was not changed: {p0}",
        "缺少必需的资源索引：{p0}（{p1}）": "Required resource index missing: {p0} ({p1})",
        "无法读取资源索引 {p0}：{p1}": "Cannot read resource index {p0}: {p1}",
        "资源索引 {p0} 格式错误：顶层必须是 JSON 对象。": "Invalid resource index {p0}: the top level must be a JSON object.",
        "资源目录不存在或不是文件夹：{p0}": "The resource directory does not exist or is not a folder: {p0}",
        "缺少必需的资源索引：{p0}（{p1}）。请检查当前资源包。": "Required resource index missing: {p0} ({p1}). Check the current resource pack.",
        "配置编辑器": "Config Editor",
        "新建": "New",
        "导入": "Import",
        "保存": "Save",
        "另存为": "Save As",
        "重命名": "Rename",
        "保存当前配置（Ctrl+S）": "Save current config (Ctrl+S)",
        "筛选配置名称": "Filter config names",
        "选择配置文件（包含子文件夹）": "Select config file (including subfolders)",
        "刷新配置列表": "Refresh config list",
        "进入页面后加载当前资源包。": "Load the current resource pack when this page opens.",
        "队伍配置": "Team Config",
        "助战槽位": "Support Slot",
        "上移一位": "Move up",
        "下移一位": "Move down",
        "删除成员": "Remove member",
        "前 4 位首发，5–6 位候补。使用右侧上下按钮调整顺序；助战不能排在第一位。": "The first 4 slots start; slots 5–6 are Reserves. Use the up/down buttons on the right to reorder. Support cannot be first.",
        "输入英文名筛选角色": "Type an English name to filter characters",
        "输入英文名筛选 AR": "Type an English name to filter AR",
        "选择角色卡面，可按英文名搜索。": "Select a character form. Search by English name.",
        "未指定 AR 时，跳过自有角色的 AR 装备设置。": "If no AR is assigned, AR equipment setup for owned characters is skipped.",
        "未指定 AR": "No AR assigned",
        "{p0} 个结果": "{p0} results",
        "没有匹配结果，请修改关键词。": "No matches. Try another keyword.",
        "当前资源：{p0} 个角色卡面，{p1} 张 AR": "Current resources: {p0} character forms, {p1} AR cards",
        "当前资源包没有可用的角色索引。已有配置内容会保留。": "The current resource pack has no usable character index. Existing config contents will be preserved.",
        "未选择": "Not selected",
        "队长": "Leader",
        "助战·候补": "Support · Reserve",
        "助战": "Support",
        "候补": "Reserve",
        "队员": "Member",
        "选择角色": "Select Character",
        "选择角色，可按英文名筛选。": "Select a character. Filter by English name.",
        "[索引缺失] {p0}": "[Not in index] {p0}",
        "新配置名称": "New config name",
        "新配置（尚未保存）": "New config (not saved)",
        "● 未保存修改 ·": "● Unsaved changes ·",
        "尚未绑定资源包": "No resource pack linked",
        "当前助战接口不支持低星角色，请选择带卡面编号的角色。": "The current Support interface does not support low-rarity characters. Select a character with a form ID.",
        "当前助战接口不支持低星角色。": "The current Support interface does not support low-rarity characters.",
        "指定助战": "Assign Support",
        "取消": "Cancel",
        "无法删除队长": "Cannot Remove Leader",
        "队伍中没有其他自有角色，请先添加一名自有角色。": "There are no other owned characters on the team. Add one first.",
        "选择新队长": "Select New Leader",
        "删除原队长前，请从其余自有角色中选择新队长。编号为调整前的队伍编号。": "Before removing the current Leader, select a new Leader from the other owned characters. Numbers refer to the team order before the change.",
        "原第 {p0} 位 · {p1}": "Previous slot {p0} · {p1}",
        "确定并删除原队长": "Confirm and Remove Leader",
        "更换助战": "Change Support",
        "此操作将清除原成员的以下附加条件：": "This will clear the following conditions from the previous member:",
        "是否继续？": "Continue?",
        "清除条件并继续": "Clear Conditions and Continue",
        "战斗脚本提醒": "Battle Script Notice",
        "仍然打开": "Open Anyway",
        "仍然保存": "Save Anyway",
        "知道了": "OK",
        "尚有未保存修改": "Unsaved Changes",
        "是否先保存当前配置？": "Save the current config first?",
        "放弃修改": "Discard Changes",
        "当前资源包不可用，无法读写编队配置。": "The current resource pack is unavailable. Team configs cannot be read or written.",
        "资源包已切换。请切回原资源包保存，或放弃修改后打开当前资源包的配置。": "The resource pack has changed. Switch back to save, or discard changes and open a config from the current resource pack.",
        "请先切回原资源包，或放弃修改后打开当前资源包的配置。": "Switch back to the original resource pack, or discard changes and open a config from the current resource pack.",
        "当前没有可用的资源包。": "No resource pack is currently available.",
        "确认期间资源包或当前配置已变化，已取消本次操作，请重新选择。": "The resource pack or current config changed during confirmation. The operation was canceled. Select again.",
        "无法读取配置列表：{p0}": "Cannot read config list: {p0}",
        "配置目录：{p0}": "Config directory: {p0}",
        "当前资源包不可用": "Current resource pack unavailable",
        "无法打开配置": "Cannot Open Config",
        "已打开配置。": "Config opened.",
        "此配置尚未指定助战，请选择助战槽位后保存。": "No Support is assigned in this config. Select a Support slot before saving.",
        "已保存：{p0}": "Saved: {p0}",
        "已重命名：{p0}": "Renamed: {p0}",
        "打开编队配置": "Open Team Config",
        "无法保存": "Cannot Save",
        "另存编队配置": "Save Team Config As",
        "重命名配置": "Rename Config",
        "这里只填写文件名；如需更换子文件夹，请使用另存为。": "Enter only a filename here. To change subfolders, use Save As.",
        "无法重命名": "Cannot Rename",
        "资源包已切换，当前未保存的编辑内容仍保留。请切回原资源包保存，或新建／打开配置并放弃这些修改。": "The resource pack has changed. Your unsaved edits are still kept. Switch back to save, or create/open a config and discard these changes.",
        "作战": "Combat",
        "官方自动": "In-game auto",
        "自定义作战": "Custom combat",
        "开场": "Opening",
        "循环": "Loop",
        "站位预览": "Position preview",
        "初始站位": "Initial positions",
        "编辑初始站位": "Edit initial positions",
        "网格尺寸": "Grid size",
        "↑ 敌方": "↑ Enemy",
        "应用": "Apply",
        "回合编排": "Turn sequence",
        "加回合": "Add turn",
        "行动角色": "Acting character",
        "回合前移": "Move turn earlier",
        "回合后移": "Move turn later",
        "删除回合": "Delete turn",
        "动作顺序": "Move sequence",
        "← 左": "← Left",
        "↑ 上": "↑ Up",
        "· 原地": "· Stay",
        "↓ 下": "↓ Down",
        "→ 右": "→ Right",
        "空槽": "Empty slot",
        "开场 {p0} 回合 · 循环 {p1} 回合": "Opening: {p0} turns · Loop: {p1} turns",
        "{p0} 执行后 · {p1} 号位 {p2}": "After {p0} · Slot {p1} {p2}",
        "移除第 {p0} 个动作": "Remove move {p0}",
        "{p0} 含有无法编辑的作战数据，原脚本会保留。": "Unsupported combat data at {p0}. The original script will be preserved.",
        "{p0} 的 {p1} 号位已空，请改选角色。": "Slot {p1} is empty in {p0}. Choose another character.",
        "{p0} 还没有动作。": "{p0} has no moves yet.",
        "每名首发角色需要独占一个格子。": "Each starting character needs a separate tile.",
        "站位必须覆盖当前首发槽位。": "Set a position for every starting slot.",
        "请先切换到自定义作战。": "Switch to custom combat first.",
        "请选择首发槽位中的行动角色。": "Choose an acting character from the starting lineup.",
        "请先把边缘的角色移入新网格，再缩小场地。": "Move the characters inside the smaller grid before resizing.",
        "自定义作战至少需要一个开场或循环回合。": "Add at least one opening or loop turn for custom combat.",
        "编辑队伍、初始站位和作战回合": "Edit the team, initial positions and combat turns",
        "原脚本（只读）": "Original script (read-only)",
        "公会": "Guild",
        "未指定公会": "No guild assigned",
        "公会名称必须是非空文字。": "Enter a guild name.",
        "助战筛选": "Support filters",
        "请先指定助战槽位。": "Select a support slot first.",
        "角色等级": "Character level",
        "宝具等级": "Sacred Artifact level",
        "技能等级": "Skill level",
        "攻击力": "Attack",
        "生命值": "Health",
        "不限": "Any",
        "选择模式": "Selection mode",
        "默认（best）": "Default (best)",
        "综合选择（best）": "All criteria (best)",
        "按首项选择（first）": "First criterion (first)",
        "原值：{p0}": "Saved value: {p0}",
        "已有种子筛选：{p0}": "Saved seed filters: {p0}",
        "恢复默认": "Reset to default",
        "{p0} 请填写非负整数，或留空。": "Enter a nonnegative whole number for {p0}, or leave it blank.",
        "未知的助战筛选条件：{p0}": "Unknown support filter: {p0}",
        "助战筛选值无效：{p0}": "Invalid support filter value for {p0}.",
        "已有种子筛选。请先恢复默认，再设置常规属性。": "Reset the saved seed filters before setting regular stats.",
    },
    "ja_jp": {
        "JSON 中存在重复字段：{p0}": "JSON に重複したフィールドがあります：{p0}",
        "不能保存或重命名链接文件，请选择普通 JSON 文件。": "リンクファイルは保存や名前の変更ができません。通常の JSON ファイルを選択してください。",
        "不能通过配置目录中的链接文件夹写入文件，请选择实际文件夹。": "設定フォルダー内のリンクフォルダーを経由してファイルを書き込むことはできません。実体のあるフォルダーを選択してください。",
        "队伍条目顺序超出六个槽位，无法安全编辑。": "チーム項目の順序が6つのスロットの範囲を超えているため、安全に編集できません。",
        "JSON 包含非法数值：{p0}": "JSON に無効な数値が含まれています：{p0}",
        "无法读取配置文件：{p0}": "設定ファイルを読み込めません：{p0}",
        "{p0} 必须是角色对象。": "{p0} はキャラクターのオブジェクトである必要があります。",
        "{p0} 缺少非空文字角色名称。": "{p0} には、空でない文字列のキャラクター名が必要です。",
        "{p0} 的卡面编号必须是正整数或正整数字符串。": "{p0} のカード番号は、正の整数または正の整数を表す文字列である必要があります。",
        "{p0} 的低星属性必须是非空文字。": "{p0} の低レア属性は、空でない文字列である必要があります。",
        "{p0} 的低星属性与卡面编号不能同时设置。": "{p0} の低レア属性とカード番号は同時に設定できません。",
        "{p0} 缺少卡面编号或低星属性。": "{p0} にカード番号または低レア属性が必要です。",
        "{p0} 不支持低星角色，请选择带卡面编号的助战。": "{p0} は低レアキャラクターに対応していません。カード番号のあるサポートを選択してください。",
        "{p0} 的 AR 必须为文字名称或 null。": "{p0} の AR は、名前の文字列または null である必要があります。",
        "配置顶层必须是 JSON 对象。": "設定の最上位は JSON オブジェクトである必要があります。",
        "team 必须是 JSON 对象。": "team は JSON オブジェクトである必要があります。",
        "team 包含无法安全编辑的成员键 {p0!r}；仅支持 LEADER、SUPPORT、2–6 和 community。": "team に安全に編集できないメンバーキー {p0!r} が含まれています。対応しているのは LEADER、SUPPORT、2–6、community のみです。",
        "队伍 {p0}": "チーム {p0}",
        "已有队员的配置缺少 LEADER，无法保持运行时槽位含义。": "メンバーが設定されていますが LEADER がないため、実行時のスロットの役割を維持できません。",
        "队伍最多只能包含六名角色。": "チームに設定できるキャラクターは最大6人です。",
        "角色槽位必须是 1–6。": "キャラクターのスロットは 1–6 である必要があります。",
        "队伍必须包含六个槽位。": "チームには6つのスロットが必要です。",
        "已选队员之间不能留空槽位。": "選択済みのメンバーの間に空きスロットは置けません。",
        "助战必须是已选队员中的 2–6 号角色。": "サポートは、選択済みメンバーの 2–6 番目のキャラクターから指定してください。",
        "角色名称必须是文字。": "キャラクター名は文字列である必要があります。",
        "请按顺序添加角色，已选队员之间不能留空槽位。": "キャラクターは順番に追加してください。選択済みのメンバーの間に空きスロットは置けません。",
        "低星属性与高星卡面编号不能同时设置。": "低レア属性と高レアのカード番号は同時に設定できません。",
        "卡面编号必须是正整数或正整数字符串。": "カード番号は、正の整数または正の整数を表す文字列である必要があります。",
        "卡面编号超出可编辑范围。": "カード番号が編集可能な範囲を超えています。",
        "第 {p0} 槽位": "スロット {p0}",
        "请先为该槽位选择角色，再设置 AR。": "先にこのスロットのキャラクターを選択してから、AR を設定してください。",
        "AR 名称必须是文字或 null。": "AR 名は文字列または null である必要があります。",
        "队长不能作为助战槽位，请选择 2–6。": "リーダーのスロットはサポートに指定できません。2–6 を選択してください。",
        "请先添加该位置的角色，再指定助战。": "先にこの位置にキャラクターを追加してから、サポートに指定してください。",
        "第 {p0} 槽位助战": "スロット {p0} のサポート",
        "只能在已选队员范围内调整顺序。": "順序を変更できるのは、選択済みのメンバーの範囲内のみです。",
        "助战不能移动到队长位置，请先选择其他自有角色担任队长。": "サポートはリーダーの位置に移動できません。先に他の所持キャラクターをリーダーにしてください。",
        "请选择另一名已选自有角色担任新队长。": "選択済みの他の所持キャラクターを新しいリーダーにしてください。",
        "删除队长后助战不能成为队长，请指定其他自有角色。": "リーダーを削除した後も、サポートをリーダーにはできません。他の所持キャラクターを指定してください。",
        "保存时队伍必须包含连续的 2–6 名角色。": "保存するには、チームに2～6人のキャラクターを空きスロットを挟まずに配置する必要があります。",
        "请为队长选择角色。": "リーダーのキャラクターを選択してください。",
        "保存时必须指定唯一助战，位置为已选队员中的 2–6 号。": "保存するには、選択済みメンバーの 2–6 番目からサポートを1人だけ指定する必要があります。",
        "配置文件名必须以 .json 结尾。": "設定ファイル名の末尾は .json である必要があります。",
        "配置所在目录不存在。": "設定の保存先フォルダーが存在しません。",
        "配置根目录不存在。": "設定のルートフォルダーが存在しません。",
        "配置文件必须保存在当前 auto_combat 目录内。": "設定ファイルは現在の auto_combat フォルダー内に保存する必要があります。",
        "配置目录内已有同名文件：{p0}。请使用全目录唯一的文件名。": "設定フォルダー内に同名のファイルがあります：{p0}。フォルダー全体で重複しないファイル名を使用してください。",
        "配置保存失败，原文件未改动：{p0}": "設定の保存に失敗しました。元のファイルは変更されていません：{p0}",
        "请先保存配置，再重命名文件。": "先に設定を保存してから、ファイル名を変更してください。",
        "原配置文件不存在，无法重命名。": "元の設定ファイルが存在しないため、名前を変更できません。",
        "重命名只能在原文件所在文件夹内进行。": "名前を変更できるのは、元のファイルと同じフォルダー内のみです。",
        "目标文件名已存在，请换一个名称。": "指定したファイル名はすでに存在します。別の名前にしてください。",
        "重命名失败，原文件未改动：{p0}": "名前の変更に失敗しました。元のファイルは変更されていません：{p0}",
        "缺少必需的资源索引：{p0}（{p1}）": "必要なリソースインデックスがありません：{p0}（{p1}）",
        "无法读取资源索引 {p0}：{p1}": "リソースインデックス {p0} を読み込めません：{p1}",
        "资源索引 {p0} 格式错误：顶层必须是 JSON 对象。": "リソースインデックス {p0} の形式が不正です。最上位は JSON オブジェクトである必要があります。",
        "资源目录不存在或不是文件夹：{p0}": "リソースのパスが存在しないか、フォルダーではありません：{p0}",
        "缺少必需的资源索引：{p0}（{p1}）。请检查当前资源包。": "必要なリソースインデックスがありません：{p0}（{p1}）。現在のリソースパックを確認してください。",
        "配置编辑器": "設定エディター",
        "新建": "新規",
        "导入": "インポート",
        "保存": "保存",
        "另存为": "名前を付けて保存",
        "重命名": "名前の変更",
        "保存当前配置（Ctrl+S）": "現在の設定を保存（Ctrl+S）",
        "筛选配置名称": "設定名で絞り込み",
        "选择配置文件（包含子文件夹）": "設定ファイルを選択（サブフォルダーを含む）",
        "刷新配置列表": "設定一覧を更新",
        "进入页面后加载当前资源包。": "このページを開くと、現在のリソースパックを読み込みます。",
        "队伍配置": "チーム設定",
        "助战槽位": "サポート枠",
        "上移一位": "1つ上へ",
        "下移一位": "1つ下へ",
        "删除成员": "メンバーを削除",
        "前 4 位首发，5–6 位候补。使用右侧上下按钮调整顺序；助战不能排在第一位。": "最初の4枠がスタメン、5–6枠が控えです。右側の上下ボタンで順序を変更できます。サポートは先頭に配置できません。",
        "输入英文名筛选角色": "英語名を入力してキャラクターを絞り込み",
        "输入英文名筛选 AR": "英語名を入力して AR を絞り込み",
        "选择角色卡面，可按英文名搜索。": "キャラクターのカードを選択します。英語名で検索できます。",
        "未指定 AR 时，跳过自有角色的 AR 装备设置。": "AR を指定しない場合、所持キャラクターの AR 装備設定をスキップします。",
        "未指定 AR": "AR の指定なし",
        "{p0} 个结果": "{p0} 件の結果",
        "没有匹配结果，请修改关键词。": "一致する結果がありません。検索キーワードを変更してください。",
        "当前资源：{p0} 个角色卡面，{p1} 张 AR": "現在のリソース：キャラクターカード {p0} 種、AR {p1} 枚",
        "当前资源包没有可用的角色索引。已有配置内容会保留。": "現在のリソースパックには利用可能なキャラクターインデックスがありません。既存の設定内容は保持されます。",
        "未选择": "未選択",
        "队长": "リーダー",
        "助战·候补": "サポート・控え",
        "助战": "サポート",
        "候补": "控え",
        "队员": "メンバー",
        "选择角色": "キャラクターを選択",
        "选择角色，可按英文名筛选。": "キャラクターを選択します。英語名で絞り込めます。",
        "[索引缺失] {p0}": "[インデックス未登録] {p0}",
        "新配置名称": "新しい設定名",
        "新配置（尚未保存）": "新規設定（未保存）",
        "● 未保存修改 ·": "● 未保存の変更 ·",
        "尚未绑定资源包": "リソースパック未連携",
        "当前助战接口不支持低星角色，请选择带卡面编号的角色。": "現在のサポート機能は低レアキャラクターに対応していません。カード番号のあるキャラクターを選択してください。",
        "当前助战接口不支持低星角色。": "現在のサポート機能は低レアキャラクターに対応していません。",
        "指定助战": "サポートに指定",
        "取消": "キャンセル",
        "无法删除队长": "リーダーを削除できません",
        "队伍中没有其他自有角色，请先添加一名自有角色。": "チームに他の所持キャラクターがいません。先に所持キャラクターを1人追加してください。",
        "选择新队长": "新しいリーダーを選択",
        "删除原队长前，请从其余自有角色中选择新队长。编号为调整前的队伍编号。": "現在のリーダーを削除する前に、他の所持キャラクターから新しいリーダーを選択してください。番号は変更前のチーム内の順番です。",
        "原第 {p0} 位 · {p1}": "変更前 {p0} 番目 · {p1}",
        "确定并删除原队长": "確定して元のリーダーを削除",
        "更换助战": "サポートを変更",
        "此操作将清除原成员的以下附加条件：": "元のメンバーの以下の追加条件を解除します：",
        "是否继续？": "続行しますか？",
        "清除条件并继续": "条件を解除して続行",
        "战斗脚本提醒": "戦闘スクリプトについて",
        "仍然打开": "そのまま開く",
        "仍然保存": "そのまま保存",
        "知道了": "確認",
        "尚有未保存修改": "未保存の変更があります",
        "是否先保存当前配置？": "先に現在の設定を保存しますか？",
        "放弃修改": "変更を破棄",
        "当前资源包不可用，无法读写编队配置。": "現在のリソースパックを利用できないため、チーム設定を読み書きできません。",
        "资源包已切换。请切回原资源包保存，或放弃修改后打开当前资源包的配置。": "リソースパックが切り替わりました。元のリソースパックに戻して保存するか、変更を破棄してから現在のリソースパックの設定を開いてください。",
        "请先切回原资源包，或放弃修改后打开当前资源包的配置。": "先に元のリソースパックに戻すか、変更を破棄してから現在のリソースパックの設定を開いてください。",
        "当前没有可用的资源包。": "現在利用できるリソースパックがありません。",
        "确认期间资源包或当前配置已变化，已取消本次操作，请重新选择。": "確認中にリソースパックまたは現在の設定が変更されたため、操作をキャンセルしました。もう一度選択してください。",
        "无法读取配置列表：{p0}": "設定一覧を読み込めません：{p0}",
        "配置目录：{p0}": "設定フォルダー：{p0}",
        "当前资源包不可用": "現在のリソースパックは利用できません",
        "无法打开配置": "設定を開けません",
        "已打开配置。": "設定を開きました。",
        "此配置尚未指定助战，请选择助战槽位后保存。": "この設定にはサポートが指定されていません。サポート枠を選択してから保存してください。",
        "已保存：{p0}": "保存しました：{p0}",
        "已重命名：{p0}": "名前を変更しました：{p0}",
        "打开编队配置": "チーム設定を開く",
        "无法保存": "保存できません",
        "另存编队配置": "チーム設定を別名で保存",
        "重命名配置": "設定名を変更",
        "这里只填写文件名；如需更换子文件夹，请使用另存为。": "ここにはファイル名のみを入力してください。サブフォルダーを変更する場合は、「名前を付けて保存」を使用してください。",
        "无法重命名": "名前を変更できません",
        "资源包已切换，当前未保存的编辑内容仍保留。请切回原资源包保存，或新建／打开配置并放弃这些修改。": "リソースパックが切り替わりました。現在の未保存の編集内容は保持されています。元のリソースパックに戻して保存するか、設定を新規作成または開いて、これらの変更を破棄してください。",
        "作战": "戦闘",
        "官方自动": "ゲーム内オート",
        "自定义作战": "カスタム戦闘",
        "开场": "開幕",
        "循环": "ループ",
        "站位预览": "配置プレビュー",
        "初始站位": "初期配置",
        "编辑初始站位": "初期配置を編集",
        "网格尺寸": "マス目のサイズ",
        "↑ 敌方": "↑ 敵側",
        "应用": "適用",
        "回合编排": "ターン編集",
        "加回合": "ターンを追加",
        "行动角色": "操作キャラ",
        "回合前移": "ターンを前へ",
        "回合后移": "ターンを後ろへ",
        "删除回合": "ターンを削除",
        "动作顺序": "移動順",
        "← 左": "← 左",
        "↑ 上": "↑ 上",
        "· 原地": "· その場",
        "↓ 下": "↓ 下",
        "→ 右": "→ 右",
        "空槽": "空き枠",
        "开场 {p0} 回合 · 循环 {p1} 回合": "開幕 {p0} ターン · ループ {p1} ターン",
        "{p0} 执行后 · {p1} 号位 {p2}": "{p0} 終了後 · {p1} 枠 {p2}",
        "移除第 {p0} 个动作": "{p0} 番目の移動を削除",
        "{p0} 含有无法编辑的作战数据，原脚本会保留。": "{p0} に編集できない戦闘データがあります。元のスクリプトを保持します。",
        "{p0} 的 {p1} 号位已空，请改选角色。": "{p0} の {p1} 枠が空です。別のキャラを選んでください。",
        "{p0} 还没有动作。": "{p0} に移動が設定されていません。",
        "每名首发角色需要独占一个格子。": "スタメンを別々のマスに配置してください。",
        "站位必须覆盖当前首发槽位。": "すべてのスタメン枠に位置を設定してください。",
        "请先切换到自定义作战。": "先にカスタム戦闘に切り替えてください。",
        "请选择首发槽位中的行动角色。": "スタメンから操作キャラを選んでください。",
        "请先把边缘的角色移入新网格，再缩小场地。": "盤面を縮小する前に、範囲外になるキャラを内側に移動してください。",
        "自定义作战至少需要一个开场或循环回合。": "カスタム戦闘には開幕またはループのターンが必要です。",
        "编辑队伍、初始站位和作战回合": "チーム、初期配置、戦闘ターンを編集",
        "原脚本（只读）": "元のスクリプト（読み取り専用）",
        "公会": "ギルド",
        "未指定公会": "ギルド未指定",
        "公会名称必须是非空文字。": "ギルド名を入力してください。",
        "助战筛选": "サポート条件",
        "请先指定助战槽位。": "先にサポート枠を選択してください。",
        "角色等级": "キャラクターレベル",
        "宝具等级": "神器レベル",
        "技能等级": "スキルレベル",
        "攻击力": "攻撃力",
        "生命值": "体力",
        "不限": "指定なし",
        "选择模式": "選択方式",
        "默认（best）": "デフォルト（best）",
        "综合选择（best）": "全項目で選ぶ（best）",
        "按首项选择（first）": "先頭の項目で選ぶ（first）",
        "原值：{p0}": "保存済みの値：{p0}",
        "已有种子筛选：{p0}": "設定済みの種条件：{p0}",
        "恢复默认": "デフォルトに戻す",
        "{p0} 请填写非负整数，或留空。": "{p0} は 0 以上の整数を入力するか、空欄にしてください。",
        "未知的助战筛选条件：{p0}": "未対応のサポート条件：{p0}",
        "助战筛选值无效：{p0}": "{p0} のサポート条件の値が無効です。",
        "已有种子筛选。请先恢复默认，再设置常规属性。": "通常の能力値を指定するには、先に種条件をデフォルトに戻してください。",
    }
}
_PLUGIN_I18N['zh_cn'] = {source: source for source in _PLUGIN_I18N['en_us']}


def _make_translator(context):
    def translate(source, **values):
        key = '$' + source
        translator = getattr(context, 'tr', None)
        text = translator(key, _PLUGIN_I18N) if callable(translator) else source
        if text == key:
            text = source
        return text.format(**values)
    return translate


class _PickerButton(DropDownPushButton):
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
            event.accept()
        else:
            super().keyPressEvent(event)


def _show_picker_popup(button, popup):
    screen = button.screen().availableGeometry()
    popup.adjustSize()
    top = button.mapToGlobal(QPoint(0, 0))
    below = top.y() + button.height()
    y = below if below + popup.height() <= screen.bottom() + 1 else top.y() - popup.height()
    x = top.x() + (button.width() - popup.width()) // 2
    popup.move(max(screen.left(), min(x, screen.right() + 1 - popup.width())),
               max(screen.top(), y))
    popup.show()


class _GuildPicker(DropDownToolButton):
    chosen = Signal(object)

    def __init__(self, editor, parent):
        super().__init__(parent)
        self.editor = editor
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedSize(82, 56)
        self.setIconSize(QSize(42, 42))
        self.setAccessibleName(editor._t('公会'))
        editor._tooltip(self, editor._t('未指定公会'))
        panel = FlyoutViewBase()
        self.popup = Flyout(panel, self, isDeleteOnClose=False)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        self.choices = ListWidget(panel)
        self.choices.setAccessibleName(editor._t('公会'))
        self.choices.setViewMode(QListView.IconMode)
        self.choices.setMovement(QListView.Static)
        self.choices.setResizeMode(QListView.Adjust)
        self.choices.setGridSize(QSize(60, 60))
        self.choices.setIconSize(QSize(44, 44))
        self.choices.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.choices)
        self.clicked.connect(self._open)
        self.choices.itemClicked.connect(self._choose)
        self.choices.itemActivated.connect(self._choose)

    def _option(self, key):
        if key is None:
            return FIF.REMOVE.icon(), self.editor._t('未指定公会')
        guilds = self.editor.catalog.communities if self.editor.catalog else {}
        if isinstance(key, str) and key in guilds:
            icon = self.editor._icon(guilds[key])
            return (FIF.FLAG.icon() if icon.isNull() else icon), key
        return FIF.QUESTION.icon(), self.editor._t('[索引缺失] {p0}', p0=key)

    def refresh(self):
        self.popup.close()
        icon, label = self._option(self.editor.document.community)
        self.setIcon(icon)
        self.setToolTip(label)
        self.setAccessibleDescription(label)

    def _open(self):
        self.editor._ensure_initialized()
        guilds = self.editor.catalog.communities if self.editor.catalog else {}
        keys = [None, *guilds]
        current = self.editor.document.community
        if current not in keys:
            keys.append(current)
        self.choices.clear()
        cell = self.choices.gridSize()
        for key in keys:
            icon, label = self._option(key)
            item = QListWidgetItem(icon, '', self.choices)
            item.setSizeHint(cell - QSize(4, 4))
            item.setData(Qt.UserRole, key)
            item.setData(Qt.AccessibleTextRole, label)
            item.setToolTip(label)
        self.choices.setCurrentRow(keys.index(current))
        cols = min(5, len(keys))
        rows = min(5, (len(keys) + cols - 1) // cols)
        self.choices.setFixedSize(cols * cell.width() + 12, rows * cell.height() + 8)
        _show_picker_popup(self, self.popup)
        self.choices.scrollToItem(self.choices.currentItem())
        self.choices.setFocus()

    def _choose(self, item):
        if self.popup.isVisible():
            key = item.data(Qt.UserRole)
            self.popup.close()
            self.chosen.emit(key)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Down):
            self.click()
            event.accept()
        else:
            super().keyPressEvent(event)


def _fold_button(text, parent):
    button = TransparentPushButton(FIF.ARROW_DOWN, text, parent)
    button.setCheckable(True)
    button.setChecked(True)
    button.toggled.connect(lambda opened: button.setIcon(FIF.ARROW_DOWN if opened else FIF.CHEVRON_RIGHT))
    return button


def _board_frame(positions):
    """Find a display origin for relative positions, including negative coordinates."""
    xs = [x for x, _ in positions.values()] or [0]
    ys = [y for _, y in positions.values()] or [0]
    rows, cols = max(ys) - min(ys) + 1, max(xs) - min(xs) + 1
    size = next((s for s in _BOARD_SIZES if s[0] >= rows and s[1] >= cols),
                (max(rows, 2), max(cols, 3)))
    return size, (-min(xs), -min(ys))


def _board_axis(length, occupied):
    # Keep long excursions visible without allocating every intervening empty tile.
    axis = []
    for point in sorted({0, length - 1, *occupied}):
        if axis:
            previous = axis[-1]
            if point - previous > 4:
                axis.append(None)
            else:
                axis.extend(range(previous + 1, point))
        axis.append(point)
    return axis


class _PositionBoard(QWidget):
    """Square tiles sized by column width. Only the formation dialog accepts input."""

    positionChanged = Signal()

    def __init__(self, editor, editable=False):
        super().__init__(editor)
        self.editor = editor
        self.editable = editable
        self.positions = {}
        self.axes = ([0, 1, 2], [0, 1])
        self.field = (2, 3)
        self.icons = {}
        self.selected = None
        self._press_slot = None
        self._press_pos = None
        self._drag_pos = None
        self._cursor = (0, 0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.StrongFocus if editable else Qt.NoFocus)
        self.setAccessibleName(editor._t('初始站位') if editable else editor._t('站位预览'))

    def display(self, positions, size):
        self.positions = dict(positions)
        self.field = size
        rows, cols = size
        self.axes = (_board_axis(cols, (p[0] for p in positions.values())),
                     _board_axis(rows, (p[1] for p in positions.values())))
        self.icons = {}
        for slot in positions:
            option = self.editor._character_option(self.editor.document.get_slot(slot))
            if option:
                self.icons[slot] = self.editor._icon(option.image_path, 160)
        self.selected = None
        self._clear_press()
        self._cursor = (0, 0)
        self._fit_height()
        self.update()

    def _tile_size(self):
        cols = len(self.axes[0])
        return max(1, (self.width() - 16 - 4 * (cols - 1)) // cols)

    def _tile(self, col, row):
        side = self._tile_size()
        return QRect(8 + col * (side + 4), 28 + row * (side + 4), side, side)

    def _fit_height(self):
        self.setFixedHeight(32 + len(self.axes[1]) * (self._tile_size() + 4))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_height()

    def _paint_piece(self, painter, rect, slot, opacity=1.0):
        painter.save()
        painter.setOpacity(opacity)
        icon = self.icons.get(slot)
        if icon and not icon.isNull():
            icon.paint(painter, rect.adjusted(2, 2, -2, -2))
        badge = QRect(rect.left() + 3, rect.bottom() - 19, 19, 17)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(24, 38, 40, 225))
        painter.drawRoundedRect(badge, 3, 3)
        painter.setPen(Qt.white)
        painter.drawText(badge, Qt.AlignCenter, str(slot))
        painter.restore()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        dark, accent = isDarkTheme(), themeColor()
        ink = QColor("white" if dark else "#162425")
        fill = QColor(accent)
        fill.setAlpha(32 if dark else 18)
        border = QColor(accent)
        border.setAlpha(150 if dark else 105)
        shell = QColor(accent)
        shell.setAlpha(24 if dark else 13)
        painter.setBrush(shell)
        painter.setPen(border)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)
        direction = self.editor._t('↑ 敌方')
        middle = self.width() // 2
        half_label = painter.fontMetrics().horizontalAdvance(direction) // 2 + 8
        painter.drawLine(9, 14, middle - half_label, 14)
        painter.drawLine(middle + half_label, 14, self.width() - 9, 14)
        painter.setPen(ink)
        painter.drawText(QRect(0, 1, self.width(), 26), Qt.AlignCenter, direction)
        occupied = {point: n for n, point in self.positions.items()}
        dragged = self._press_slot if self._drag_pos is not None else None
        target = self._hit(self._drag_pos) if dragged is not None else None
        floating = None
        xs, ys = self.axes
        for row, y in enumerate(ys):
            for col, x in enumerate(xs):
                rect = self._tile(col, row).adjusted(1, 1, -1, -1)
                if x is None or y is None:
                    painter.setPen(ink)
                    painter.drawText(rect, Qt.AlignCenter, "⋯" if x is None else "⋮")
                    continue
                cell = (x, y)
                slot = occupied.get(cell)
                source = dragged is not None and slot == dragged
                destination = cell == target and not source
                outside = not (0 <= x < self.field[1] and 0 <= y < self.field[0])
                focused = self.editable and dragged is None and self.hasFocus() and self._cursor == (col, row)
                highlighted = focused or (slot is not None and slot == self.selected)
                pen = QPen(accent if highlighted else border, 2 if highlighted else 1)
                if outside or source:
                    pen.setStyle(Qt.DashLine)
                painter.setPen(pen)
                painter.setBrush(fill)
                painter.drawRoundedRect(rect, 5, 5)
                if source:
                    floating = rect.translated(self._drag_pos - self._press_pos)
                    replacement = occupied.get(target)
                    if replacement is not None and replacement != dragged:
                        self._paint_piece(painter, rect, replacement, 0.55)
                    else:
                        self._paint_piece(painter, rect, dragged, 0.18)
                elif slot:
                    self._paint_piece(painter, rect, slot, 0.42 if destination else 1.0)
                elif self.editable:
                    painter.setPen(border)
                    painter.drawText(rect, Qt.AlignCenter, "+")
                if destination:
                    painter.setBrush(Qt.NoBrush)
                    painter.setPen(QPen(accent, 3))
                    painter.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), 5, 5)
        if floating is not None:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, 60))
            painter.drawRoundedRect(floating.translated(1, 2), 5, 5)
            painter.setPen(QPen(accent, 1))
            painter.setBrush(QColor("#273237" if dark else "#f5fafa"))
            painter.drawRoundedRect(floating, 5, 5)
            self._paint_piece(painter, floating, dragged)
        painter.end()

    def _hit(self, point):
        for row, y in enumerate(self.axes[1]):
            for col, x in enumerate(self.axes[0]):
                if x is not None and y is not None and self._tile(col, row).contains(point):
                    return x, y
        return None

    def _occupant(self, point):
        return next((n for n, pos in self.positions.items() if pos == point), None)

    def _activate(self, point, dragged=None):
        slot = dragged or self.selected
        if slot:
            self.selected = None
            if self.positions[slot] != point:
                _place_slot(self.positions, slot, point)
                self.positionChanged.emit()
        else:
            self.selected = self._occupant(point)
        self.update()

    def _clear_press(self):
        if self._drag_pos is not None:
            self.unsetCursor()
            self.update()
        self._press_slot = self._press_pos = self._drag_pos = None

    def _past_drag_threshold(self, pos):
        return (self._press_slot is not None
                and (pos - self._press_pos).manhattanLength() >= QApplication.startDragDistance())

    def mousePressEvent(self, event):
        if self.editable and event.button() == Qt.LeftButton:
            self.setFocus(Qt.MouseFocusReason)
            self._press_pos = event.position().toPoint()
            self._press_slot = self._occupant(self._hit(self._press_pos))
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_slot is None or not (event.buttons() & Qt.LeftButton):
            return super().mouseMoveEvent(event)
        pos = event.position().toPoint()
        if self._drag_pos is None:
            if not self._past_drag_threshold(pos):
                return
            self.selected = None
            self.setCursor(Qt.ClosedHandCursor)
        self._drag_pos = pos
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event):
        if not self.editable or event.button() != Qt.LeftButton:
            return super().mouseReleaseEvent(event)
        if self._press_pos is not None:
            pos = event.position().toPoint()
            point = self._hit(pos)
            start = self._hit(self._press_pos)
            dragged = self._press_slot if self._drag_pos is not None or self._past_drag_threshold(pos) else None
            self._clear_press()
            if point is not None and (dragged is not None or point == start):
                self._cursor = self.axes[0].index(point[0]), self.axes[1].index(point[1])
                self._activate(point, dragged)
        event.accept()

    def focusOutEvent(self, event):
        self._clear_press()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if self.editable:
            if self._press_pos is not None:
                if event.key() == Qt.Key_Escape:
                    self._clear_press()
                event.accept()
                return
            col, row = self._cursor
            xs, ys = self.axes
            if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
                if xs[col] is not None and ys[row] is not None:
                    self._activate((xs[col], ys[row]))
                return
            arrows = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}
            if event.key() in arrows:
                dx, dy = arrows[event.key()]
                self._cursor = (min(max(col + dx, 0), len(xs) - 1), min(max(row + dy, 0), len(ys) - 1))
                self.update()
                return
        super().keyPressEvent(event)


class _SupportFilters(QWidget):
    def __init__(self, editor, parent):
        super().__init__(parent)
        self.editor = editor
        self._t = editor._t
        self.inputs = {}
        self.setAccessibleName(self._t('助战筛选'))
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        grid.addWidget(BodyLabel(self.accessibleName(), self), 0, 0, 1, 5)
        self.reset_button = TransparentPushButton(self._t('恢复默认'), self)
        self.reset_button.clicked.connect(self._reset)
        grid.addWidget(self.reset_button, 0, 5, Qt.AlignRight)
        labels = (self._t('角色等级'), self._t('宝具等级'), self._t('技能等级'),
                  self._t('攻击力'), self._t('生命值'))
        validator = QRegularExpressionValidator(QRegularExpression('[0-9]*'), self)
        for col, (key, title) in enumerate(zip(_SUPPORT_STATS, labels)):
            field = LineEdit(self)
            field.setValidator(validator)
            field.setClearButtonEnabled(True)
            field.setPlaceholderText(self._t('不限'))
            field.setAccessibleName(f"{title} · {key}")
            field.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            field.setMinimumWidth(52)
            field.textChanged.connect(lambda text, k=key: self._number_changed(k, text))
            self.inputs[key] = field
            label = CaptionLabel(title, self)
            label.setBuddy(field)
            label.setWordWrap(True)
            grid.addWidget(label, 1, col)
            grid.addWidget(field, 2, col)
            grid.setColumnStretch(col, 1)
        self.mode = ComboBox(self)
        self.mode.setMinimumWidth(128)
        self.mode.setMinimumHeight(self.inputs["Level"].minimumHeight())
        self.mode.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.mode.setAccessibleName(self._t('选择模式'))
        self.mode.addItem(self._t('默认（best）'), userData=None)
        self.mode.addItem(self._t('综合选择（best）'), userData="best")
        self.mode.addItem(self._t('按首项选择（first）'), userData="first")
        self.mode.currentIndexChanged.connect(lambda i: self._apply({"select_mode": self.mode.itemData(i)}))
        mode_label = CaptionLabel(self.mode.accessibleName(), self)
        mode_label.setBuddy(self.mode)
        grid.addWidget(mode_label, 1, 5)
        grid.addWidget(self.mode, 2, 5)
        grid.setColumnStretch(5, 2)
        self.seed_note = CaptionLabel(self)
        self.seed_note.setWordWrap(True)
        grid.addWidget(self.seed_note, 3, 0, 1, 6)

    def _member(self):
        document = self.editor.document
        return document.get_slot(document.support_slot) if document.support_slot is not None else {}

    def refresh(self):
        member = self._member()
        self.setEnabled(bool(member))
        self.setToolTip('' if member else self._t('请先指定助战槽位。'))
        for key, field in self.inputs.items():
            value = member.get(key, "")
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            if field.text() != text:
                with QSignalBlocker(field):
                    field.setText(text)
        with QSignalBlocker(self.mode):
            if self.mode.dropMenu is not None:
                self.mode._closeComboMenu()
            if self.mode.count() > 3:
                self.mode.removeItem(3)
            mode = member.get("select_mode")
            if "select_mode" in member and mode not in ("best", "first"):
                self.mode.addItem(self._t('原值：{p0}', p0=json.dumps(mode, ensure_ascii=False)), userData=mode)
                self.mode.setCurrentIndex(3)
            else:
                self.mode.setCurrentIndex(self.mode.findData(mode))
        seeds = [f"{k}={member[k]}" for k in _SEED_STATS if k in member]
        self.seed_note.setText(self._t('已有种子筛选：{p0}', p0=", ".join(seeds)) if seeds else '')
        self.seed_note.setVisible(bool(seeds))
        self.reset_button.setEnabled(any(key in member for key in _SUPPORT_FILTER_KEYS))

    def _reset(self):
        self._apply(dict.fromkeys(_SUPPORT_FILTER_KEYS))

    def _number_changed(self, key, text):
        if not self.isEnabled():
            return
        try:
            value = int(text) if text else None
        except ValueError:
            self.refresh()
            self.editor.status_label.setText(self._t('{p0} 请填写非负整数，或留空。', p0=key))
            return
        member = self._member()
        previous = member.get(key)
        if (value is None and key not in member) or (type(previous) is int and previous == value):
            return
        self._apply({key: value})

    def _apply(self, edits):
        if not self.isEnabled():
            return
        try:
            self.editor._assert_scope()
            self.editor.document.set_support_filters(edits)
        except ValidationError as error:
            self.editor.status_label.setText(str(error))
        else:
            self.editor._mark_dirty()
        self.refresh()


class _FormationDialog(MessageBoxBase):
    def __init__(self, editor, positions, size):
        super().__init__(editor.window())
        self._t = editor._t
        self.field = size
        self.widget.setMinimumWidth(min(450, editor.window().width()))
        self.viewLayout.addWidget(SubtitleLabel(self._t('编辑初始站位'), self))
        self.sizes = ComboBox(self)
        self.sizes.setMinimumSize(84, 36)
        self.sizes.setAccessibleName(self._t('网格尺寸'))
        for rows, cols in dict.fromkeys((*_BOARD_SIZES, size)):
            self.sizes.addItem(f"{rows} × {cols}", userData=(rows, cols))
        self.sizes.setCurrentIndex(self.sizes.findData(size))
        self.viewLayout.addWidget(self.sizes, 0, Qt.AlignLeft)
        self.board = _PositionBoard(editor, editable=True)
        self._display_board(positions)
        self.viewLayout.addWidget(self.board, 0, Qt.AlignHCenter)
        self.issue = CaptionLabel(self)
        self.issue.setWordWrap(True)
        self.issue.hide()
        self.board.positionChanged.connect(self.issue.hide)
        self.viewLayout.addWidget(self.issue)
        self.sizes.currentIndexChanged.connect(self._resize_field)
        self.yesButton.setText(self._t('应用'))
        self.cancelButton.setText(self._t('取消'))
        self.buttonLayout.removeWidget(self.yesButton)
        self.buttonLayout.removeWidget(self.cancelButton)
        self.buttonLayout.addStretch()
        self.buttonLayout.addWidget(self.cancelButton)
        self.buttonLayout.addWidget(self.yesButton)

    def _display_board(self, positions):
        self.board.display(positions, self.field)
        xs, ys = self.board.axes
        available = max(96, self.parentWidget().height() - 242)
        side = max(8, (available - 32) // len(ys) - 4)
        self.board.setFixedWidth(min(330, 12 + (side + 4) * len(xs)))

    def _resize_field(self, index):
        rows, cols = self.sizes.itemData(index)
        if any(x >= cols or y >= rows for x, y in self.board.positions.values()):
            self.sizes.blockSignals(True)
            self.sizes.setCurrentIndex(self.sizes.findData(self.field))
            self.sizes.blockSignals(False)
            self.issue.setText(self._t('请先把边缘的角色移入新网格，再缩小场地。'))
            self.issue.show()
            return
        self.issue.hide()
        self.field = (rows, cols)
        self._display_board(self.board.positions)


class _CombatEditor(SimpleCardWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self._t = editor._t
        self.plan = None
        self.phase = "opening"
        self.active = {"opening": 0, "loop": 0}
        self.field = _BOARD_SIZES[0]
        self.origin = (0, 0)
        self.directions = {
            "L": self._t('← 左'), "U": self._t('↑ 上'), "S": self._t('· 原地'),
            "D": self._t('↓ 下'), "R": self._t('→ 右'),
        }

        card = QVBoxLayout(self)
        card.setContentsMargins(16, 14, 16, 14)
        heading = QHBoxLayout()
        self.fold = _fold_button(self._t('作战'), self)
        heading.addWidget(self.fold)
        heading.addStretch()
        self.summary = CaptionLabel(self)
        heading.addWidget(self.summary)
        card.addLayout(heading)
        self.body = QWidget(self)
        card.addWidget(self.body)
        self.fold.toggled.connect(self.body.setVisible)
        content = QVBoxLayout(self.body)
        content.setContentsMargins(0, 0, 0, 0)
        modes = QHBoxLayout()
        self.mode_buttons = {}
        for enabled, label in ((False, self._t('官方自动')), (True, self._t('自定义作战'))):
            button = TogglePushButton(label, self)
            button.clicked.connect(lambda checked, mode=enabled: self._set_mode(mode))
            modes.addWidget(button)
            self.mode_buttons[enabled] = button
        modes.addStretch()
        content.addLayout(modes)
        self.workspace = None
        self.issue = CaptionLabel(self)
        self.issue.setWordWrap(True)
        content.addWidget(self.issue)

    def _build_workspace(self):
        editor = self.editor
        self.workspace = QWidget(self.body)
        self.body.layout().insertWidget(1, self.workspace)
        columns = QHBoxLayout(self.workspace)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(18)

        left = QVBoxLayout()
        left.setAlignment(Qt.AlignTop)
        board_header = QHBoxLayout()
        board_header.addWidget(StrongBodyLabel(self._t('站位预览'), self))
        board_header.addStretch()
        self.edit_formation = PushButton(self._t('编辑初始站位'), self)
        self.edit_formation.clicked.connect(self._edit_formation)
        board_header.addWidget(self.edit_formation)
        left.addLayout(board_header)
        self.board = _PositionBoard(editor)
        left.addWidget(self.board)
        self.result = CaptionLabel(self)
        self.result.setWordWrap(True)
        left.addWidget(self.result)
        columns.addLayout(left, 1)

        right = QVBoxLayout()
        right.setAlignment(Qt.AlignTop)
        columns.addLayout(right, 2)
        right.addWidget(StrongBodyLabel(self._t('回合编排'), self))
        phases = QHBoxLayout()
        self.phase_buttons = {}
        self.phase_names = {"opening": self._t('开场'), "loop": self._t('循环')}
        for phase, name in self.phase_names.items():
            button = TogglePushButton(name, self)
            button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            button.clicked.connect(lambda checked, value=phase: self._select_phase(value))
            phases.addWidget(button, 1)
            self.phase_buttons[phase] = button
        right.addLayout(phases)
        self.turn_bar = self._flow(right)
        self.add_turn = PushButton(FIF.ADD, self._t('加回合'), self)
        self.add_turn.clicked.connect(self._add_turn)
        self.turn_bar.addWidget(self.add_turn)
        self.turn_editor = SimpleCardWidget(self)
        right.addWidget(self.turn_editor)
        editing = QVBoxLayout(self.turn_editor)
        toolbar = QHBoxLayout()
        toolbar.addWidget(BodyLabel(self._t('行动角色'), self))
        self.actor = ComboBox(self)
        self.actor.setAccessibleName(self._t('行动角色'))
        self.actor.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.actor.activated.connect(self._set_actor)
        toolbar.addWidget(self.actor, 1)
        self.earlier = ToolButton(FIF.UP, self)
        self.later = ToolButton(FIF.DOWN, self)
        self.remove = ToolButton(FIF.DELETE, self)
        for button, label, callback in ((self.earlier, self._t('回合前移'), lambda: self._move_turn(-1)),
                                        (self.later, self._t('回合后移'), lambda: self._move_turn(1)),
                                        (self.remove, self._t('删除回合'), self._remove_turn)):
            editor._tooltip(button, label)
            button.setAccessibleName(label)
            button.clicked.connect(callback)
            toolbar.addWidget(button)
        editing.addLayout(toolbar)
        editing.addWidget(CaptionLabel(self._t('动作顺序'), self))
        self.step_bar = self._flow(editing)
        directions = self._flow(editing)
        for key, label in self.directions.items():
            button = PushButton(label, self)
            button.clicked.connect(lambda checked, step=key: self._edit_step(step))
            directions.addWidget(button)

    def _flow(self, layout):
        row = QWidget(self)
        flow = FlowLayout(row)
        flow.setContentsMargins(0, 0, 0, 0)
        flow.setHorizontalSpacing(4)
        flow.setVerticalSpacing(4)
        layout.addWidget(row)
        return flow

    def _set_mode(self, enabled):
        if enabled != self.plan.enabled:
            self._apply(self.plan.set_enabled, enabled, min(4, self.editor.document.member_count))
        else:
            self.mode_buttons[enabled].setChecked(True)

    def _select_phase(self, phase):
        self.phase = phase
        self.refresh()

    def _select_turn(self, index):
        self.active[self.phase] = index
        self.refresh()

    def _apply(self, operation, *args, select=None):
        try:
            self.editor._assert_scope()
            operation(*args)
            if select is not None:
                self.active[self.phase] = select
            self.editor._changed(team_changed=False)
        except ValidationError as error:
            self.editor.status_label.setText(str(error))
            self.refresh()

    def _add_turn(self):
        turns = self.plan.turns[self.phase]
        slot = int(turns[-1]["char"]) if turns else 1
        if slot not in self.plan.positions():
            slot = 1
        self._apply(self.plan.add_turn, self.phase, slot, select=len(turns))

    def _move_turn(self, delta):
        index = self.active[self.phase]
        self._apply(self.plan.move_turn, self.phase, index, index + delta, select=index + delta)

    def _remove_turn(self):
        self._apply(self.plan.remove_turn, self.phase, self.active[self.phase])

    def _set_actor(self, index):
        if index >= 0:
            slot = self.actor.itemData(index)
            active = self.active[self.phase]
            if int(self.plan.turns[self.phase][active]["char"]) != slot:
                self._apply(self.plan.set_actor, self.phase, active, slot)

    def _edit_step(self, step):
        self._apply(self.plan.add_step, self.phase, self.active[self.phase], step)

    def _remove_step(self, index):
        self._apply(self.plan.remove_step, self.phase, self.active[self.phase], index)

    def _project(self, positions):
        x0, y0 = self.origin
        return {n: (x + x0, y + y0) for n, (x, y) in positions.items()}

    def _edit_formation(self):
        state = self.editor._operation_state()
        dialog = _FormationDialog(self.editor, self._project(self.plan.positions()), self.field)
        try:
            if not dialog.exec():
                return
            self.editor._check_operation(state)
            self.editor._assert_scope()
            positions = dialog.board.positions
            changed = self.plan.set_formation(positions)
            self.field, self.origin = dialog.field, positions[1]
            if changed:
                self.editor._changed(team_changed=False)
            else:
                self.refresh()
        except ValidationError as error:
            self.editor.status_label.setText(str(error))
        finally:
            dialog.deleteLater()

    def _draw_turns(self, turns, names, index):
        empty = self._t('空槽')
        while self.turn_bar.count() - 1 > len(turns):
            button = self.turn_bar.takeAt(self.turn_bar.count() - 2)
            button.hide()
            button.deleteLater()
        for i, turn in enumerate(turns):
            label = f'{i + 1:02d}  {names.get(int(turn["char"]), empty)}'
            if i == self.turn_bar.count() - 1:
                button = TogglePushButton(self.turn_bar.parentWidget())
                button.clicked.connect(lambda checked, n=i: self._select_turn(n))
                self.turn_bar.insertWidget(i, button)
            else:
                button = self.turn_bar.itemAt(i).widget()
            button.setText(label)
            button.setChecked(i == index)
        self.add_turn.setEnabled(bool(names))

    def _draw_steps(self, steps):
        while self.step_bar.count() > len(steps):
            button = self.step_bar.takeAt(self.step_bar.count() - 1)
            button.hide()
            button.deleteLater()
        for i, step in enumerate(steps):
            if i == self.step_bar.count():
                button = PrimaryPushButton(self.step_bar.parentWidget())
                self.editor._tooltip(button, self._t('移除第 {p0} 个动作', p0=i + 1))
                button.clicked.connect(lambda checked, n=i: self._remove_step(n))
                self.step_bar.addWidget(button)
            else:
                button = self.step_bar.itemAt(i).widget()
            if button.text() != self.directions[step]:
                button.setText(self.directions[step])
                button.setAccessibleName(f"{button.toolTip()} · {button.text()}")

    def refresh(self):
        plan = self.editor.document.combat
        if self.plan is not plan:
            self.plan = plan
            self.phase = "loop" if not plan.turns["opening"] and plan.turns["loop"] else "opening"
            self.active = {"opening": 0, "loop": 0}
            self.field, self.origin = _board_frame(plan.positions() if plan.enabled and not plan.read_only_reason else {})
        for value, button in self.mode_buttons.items():
            button.setChecked(not plan.read_only_reason and value == plan.enabled)
            button.setEnabled(not plan.read_only_reason)
        editable = plan.enabled and not plan.read_only_reason
        if editable and self.workspace is None:
            self._build_workspace()
        if self.workspace is not None:
            self.workspace.setVisible(bool(editable))
        issue = plan.read_only_reason or plan.error()
        self.issue.setText(issue)
        self.issue.setVisible(bool(issue))
        if plan.read_only_reason:
            self.summary.setText(self._t('原脚本（只读）'))
            return
        if not plan.enabled:
            self.summary.setText(self.mode_buttons[False].text())
            return
        self.summary.setText(self._t('开场 {p0} 回合 · 循环 {p1} 回合', p0=len(plan.turns["opening"]),
                                     p1=len(plan.turns["loop"])))
        initial = plan.positions()
        rows, cols = self.field
        if any(not (0 <= x < cols and 0 <= y < rows) for x, y in self._project(initial).values()):
            size, self.origin = _board_frame(initial)
            self.field = max(rows, size[0]), max(cols, size[1])
        names = {n: self.editor.document.get_slot(n)["name"] for n in initial}
        self.edit_formation.setEnabled(bool(names))
        for phase, button in self.phase_buttons.items():
            button.setText(f'{self.phase_names[phase]}  {len(plan.turns[phase])}')
            button.setChecked(self.phase == phase)
        turns = plan.turns[self.phase]
        index = max(0, min(self.active[self.phase], len(turns) - 1))
        self.active[self.phase] = index
        self._draw_turns(turns, names, index)
        positions, last, stopped = plan.preview(self.phase, index)
        self.board.display(self._project(positions), self.field)
        caption = self._t('初始站位')
        if last:
            stage, n = last
            slot = int(plan.turns[stage][n]["char"])
            caption = self._t('{p0} 执行后 · {p1} 号位 {p2}', p0=plan.turn_label(stage, n), p1=slot, p2=names[slot])
        self.result.setText(caption)
        if stopped and stopped != issue:
            self.issue.setText(stopped)
            self.issue.show()
        self.turn_editor.setVisible(bool(turns))
        if not turns:
            return
        self.actor.clear()
        slot = int(turns[index]["char"])
        for n, name in names.items():
            self.actor.addItem(f"{n} · {name}", userData=n)
        if slot not in names:
            self.actor.addItem(f'{slot} · {self._t("空槽")}', userData=slot)
        self.actor.setCurrentIndex(self.actor.findData(slot))
        self.earlier.setEnabled(index > 0)
        self.later.setEnabled(index + 1 < len(turns))
        self._draw_steps(turns[index]["action"])


class ConfigEditorWidget(QWidget):
    """A plugin page composed from the same Fluent controls as the host."""

    def __init__(self, parent=None, resource_root=None, data_dir=None, context=None):
        super().__init__(parent)
        self._t = _make_translator(context)
        self.setObjectName('mah_config_editor')
        self.setWindowTitle(self._t('配置编辑器'))
        self.context = context
        self.document = ConfigDocument.new(translate=self._t)
        self.catalog = None
        self._dirty = False
        self._updating = False
        self._initialized = False
        self._scope_blocked = False
        self._connections = []
        self._icon_cache = {}
        self._filtered_window = None
        self._resource_root = Path(resource_root).resolve() if resource_root else None
        self.data_dir = Path(data_dir).resolve() if data_dir else default_config_dir(context)
        self._bundle_root = active_bundle_root(context) if context is not None else self._resource_root

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)
        toolbar = QHBoxLayout()
        toolbar.addWidget(SubtitleLabel(self._t('配置编辑器'), self))
        toolbar.addStretch(1)
        for text, callback, primary in (
            (self._t('新建'), self.new_document, False),
            (self._t('导入'), self._open_clicked, False),
            (self._t('另存为'), self._save_as_clicked, False),
            (self._t('重命名'), self._rename_clicked, False),
            (self._t('保存'), self._save_clicked, True),
        ):
            button = (PrimaryPushButton if primary else PushButton)(text, self)
            button.clicked.connect(lambda _checked=False, cb=callback: cb())
            if primary:
                self._tooltip(button, self._t('保存当前配置（Ctrl+S）'))
            toolbar.addWidget(button)
        self.save_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Save), self)
        self.save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.save_shortcut.activated.connect(lambda: self._save_clicked())
        layout.addLayout(toolbar)
        self.file_label = CaptionLabel(self)
        self.file_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.file_label)

        files = QHBoxLayout()
        self.config_search = SearchLineEdit(self)
        self.config_search.setPlaceholderText(self._t('筛选配置名称'))
        self.config_search.setMaximumWidth(260)
        self.config_search.textChanged.connect(self._refresh_config_files)
        files.addWidget(self.config_search)
        self.config_combo = ComboBox(self)
        self.config_combo.setPlaceholderText(self._t('选择配置文件（包含子文件夹）'))
        self.config_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.config_combo.activated.connect(self._config_selected)
        files.addWidget(self.config_combo, 1)
        refresh = ToolButton(FIF.UPDATE, self)
        self._tooltip(refresh, self._t('刷新配置列表'))
        refresh.clicked.connect(self._refresh_config_files)
        files.addWidget(refresh)
        layout.addLayout(files)

        self.resource_label = CaptionLabel(self._t('进入页面后加载当前资源包。'), self)
        self.resource_label.setWordWrap(True)
        layout.addWidget(self.resource_label)
        self.page_scroll = ScrollArea(self)
        self.page_scroll.setWidgetResizable(True)
        layout.addWidget(self.page_scroll, 1)
        page = QWidget()
        sections = QVBoxLayout(page)
        sections.setContentsMargins(0, 0, 8, 0)
        sections.setAlignment(Qt.AlignTop)
        self.team_card = SimpleCardWidget(page)
        self.team_card.setMaximumWidth(1080)
        sections.addWidget(self.team_card)
        team = QVBoxLayout(self.team_card)
        team.setContentsMargins(16, 14, 16, 14)
        heading = QHBoxLayout()
        self.team_fold = _fold_button(self._t('队伍配置'), self.team_card)
        heading.addWidget(self.team_fold)
        heading.addStretch(1)
        heading.addWidget(BodyLabel(self._t('助战槽位'), self.team_card))
        self.support_combo = ComboBox(self.team_card)
        self.support_combo.setMinimumWidth(160)
        self.support_combo.currentIndexChanged.connect(self._support_changed)
        heading.addWidget(self.support_combo)
        team.addLayout(heading)

        contents = QWidget(self.team_card)
        self.team_fold.toggled.connect(contents.setVisible)
        rows_layout = QVBoxLayout(contents)
        rows_layout.setContentsMargins(0, 4, 0, 4)
        rows_layout.setSpacing(10)
        self.rows = []
        for slot in range(1, 7):
            card = SimpleCardWidget(contents)
            line = QHBoxLayout(card)
            line.setContentsMargins(12, 6, 12, 6)
            line.setSpacing(10)
            number = StrongBodyLabel(str(slot), card)
            number.setMinimumWidth(20)
            line.addWidget(number)
            role = BodyLabel(card)
            role.setMinimumWidth(60)
            line.addWidget(role)
            character = self._make_picker('character', slot, card)
            ar = self._make_picker('ar', slot, card)
            character.setMaximumWidth(365)
            ar.setMaximumWidth(345)
            line.addWidget(character, 1)
            line.addWidget(ar, 1)
            up, down, remove = (ToolButton(icon, card) for icon in (FIF.UP, FIF.DOWN, FIF.DELETE))
            for button, text in ((up, self._t('上移一位')), (down, self._t('下移一位')), (remove, self._t('删除成员'))):
                self._tooltip(button, text)
                line.addWidget(button)
            line.addStretch(0)
            up.clicked.connect(lambda _checked=False, n=slot: self._reorder_character(n, n - 1))
            down.clicked.connect(lambda _checked=False, n=slot: self._reorder_character(n, n + 1))
            remove.clicked.connect(lambda _checked=False, n=slot: self._remove_character(n))
            self.rows.append(SimpleNamespace(
                slot=slot, role_label=role, character_combo=character, ar_combo=ar,
                up_button=up, down_button=down, remove_button=remove,
            ))
            rows_layout.addWidget(card)
        team.addWidget(contents)
        note = CaptionLabel(self._t('前 4 位首发，5–6 位候补。使用右侧上下按钮调整顺序；助战不能排在第一位。'), self.team_card)
        note.setWordWrap(True)
        team.addWidget(note)
        self.team_fold.toggled.connect(note.setVisible)
        self.team_footer = QWidget(self.team_card)
        footer = QHBoxLayout(self.team_footer)
        footer.setContentsMargins(0, 4, 0, 0)
        footer.setSpacing(24)
        guild = QVBoxLayout()
        self.guild_picker = _GuildPicker(self, self.team_footer)
        self.guild_picker.chosen.connect(self._community_changed)
        guild_label = BodyLabel(self._t('公会'), self.team_footer)
        guild_label.setBuddy(self.guild_picker)
        guild.addWidget(guild_label)
        guild.addWidget(self.guild_picker)
        guild.addStretch(1)
        footer.addLayout(guild)
        self.support_filters = _SupportFilters(self, self.team_footer)
        footer.addWidget(self.support_filters, 1, Qt.AlignTop)
        team.addWidget(self.team_footer)
        self.team_fold.toggled.connect(self.team_footer.setVisible)
        self.combat_card = _CombatEditor(self)
        self.combat_card.setMaximumWidth(1080)
        sections.addWidget(self.combat_card)
        self.page_scroll.setWidget(page)
        self.page_scroll.enableTransparentBackground()
        self.status_label = BodyLabel(self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self._sync_ui()
        self._bind_context()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def _tooltip(self, widget, text):
        try:
            from app.common.fluent_tooltip import apply_fluent_tooltip
        except ImportError:
            widget.setToolTip(text)
            widget.installEventFilter(ToolTipFilter(widget))
        else:
            apply_fluent_tooltip(widget, text)

    def _make_picker(self, kind, slot, parent):
        button = _PickerButton('', parent)
        button.setFocusPolicy(Qt.StrongFocus)
        button.setMinimumHeight(56)
        button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        button.setMinimumWidth(145)
        # Fluent's button icon is designed for small symbols. Put portraits and
        # text in its normal layout so their reserved spaces never overlap.
        content = QHBoxLayout(button)
        content.setContentsMargins(12, 4, 32, 4)
        content.setSpacing(8)
        image = IconWidget(button)
        image.setFixedSize(44, 44)
        image.setAttribute(Qt.WA_TransparentForMouseEvents)
        label = BodyLabel(button)
        label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        label.setAttribute(Qt.WA_TransparentForMouseEvents)
        content.addWidget(image)
        content.addWidget(label, 1)
        panel = FlyoutViewBase()
        menu = Flyout(panel, button, isDeleteOnClose=False)
        box = QVBoxLayout(panel)
        box.setContentsMargins(10, 10, 10, 10)
        search = SearchLineEdit(panel)
        search.setPlaceholderText(self._t('输入英文名筛选角色') if kind == 'character' else self._t('输入英文名筛选 AR'))
        box.addWidget(search)
        choices = ListWidget(panel)
        choices.setIconSize(QSize(48, 48))
        choices.setUniformItemSizes(True)
        box.addWidget(choices, 1)
        count = CaptionLabel(panel)
        box.addWidget(count)
        button.picker = SimpleNamespace(
            kind=kind, slot=slot, menu=menu,
            search=search, choices=choices, count=count, options=[], image=image,
            label=label, text='',
        )
        button.clicked.connect(lambda _checked=False, b=button: self._open_picker(b))
        search.textChanged.connect(lambda _text, b=button: self._filter_picker(b))
        choices.itemClicked.connect(lambda item, b=button: self._picker_selected(b, item))
        search.returnPressed.connect(lambda b=button: self._picker_return(b))
        label.picker_button = button
        label.installEventFilter(self)
        self._tooltip(button, self._t('选择角色卡面，可按英文名搜索。') if kind == 'character'
                      else self._t('未指定 AR 时，跳过自有角色的 AR 装备设置。'))
        return button

    def _open_picker(self, button):
        self._prepare_picker(button)
        picker = button.picker
        popup = picker.menu
        screen = button.screen().availableGeometry()
        popup.view.setFixedSize(min(550, screen.width() - 30), min(420, screen.height() // 2))
        _show_picker_popup(button, popup)
        picker.search.setFocus()

    def _option_label(self, option):
        return option.label if option.indexed else self._t('[索引缺失] {p0}', p0=option.label)

    def _set_picker_display(self, button, text, image_path=None):
        picker = button.picker
        picker.text = text
        icon = self._icon(image_path)
        picker.image.setIcon(icon)
        picker.image.setVisible(not icon.isNull())
        button.setAccessibleName(text)
        button.setToolTip(text)
        self._fit_picker_text(button)

    def _fit_picker_text(self, button):
        picker = button.picker
        picker.label.setText(picker.label.fontMetrics().elidedText(
            picker.text, Qt.ElideRight, max(0, picker.label.width())))

    def _prepare_picker(self, button):
        self._ensure_initialized()
        picker = button.picker
        options = list(self.catalog.characters if picker.kind == 'character' else self.catalog.ars) if self.catalog else []
        if picker.kind == 'character' and picker.slot == self.document.support_slot:
            options = [option for option in options if option.variant_id is not None]
        info = self.document.get_slot(picker.slot)
        current = self._character_option(info) if picker.kind == 'character' else self._ar_option(info)
        # A missing option belongs only to this document, never to the catalogue.
        if current is not None and not any(option.key == current.key for option in options):
            options.append(current)
        picker.options = options
        if picker.search.text():
            picker.search.clear()
        else:
            self._filter_picker(button)

    def _icon(self, path, extent=64):
        if path is None:
            return QIcon()
        key = (str(path), extent)
        if key not in self._icon_cache:
            pixmap = QPixmap(str(path))
            self._icon_cache[key] = QIcon(pixmap.scaled(
                extent, extent, Qt.KeepAspectRatio, Qt.SmoothTransformation,
            )) if not pixmap.isNull() else QIcon()
        return self._icon_cache[key]

    def _filter_picker(self, button):
        picker = button.picker
        query = picker.search.text().strip().casefold()
        picker.choices.clear()
        if picker.kind == 'ar' and not query:
            item = QListWidgetItem(self._t('未指定 AR'))
            item.setData(Qt.UserRole, None)
            item.setSizeHint(QSize(1, 64))
            picker.choices.addItem(item)
        matches = [option for option in picker.options
                   if all(part in (option.label + ' ' + str(getattr(option, 'jp_name', '') or '')).casefold()
                          for part in query.split())]
        for option in matches:
            label = self._option_label(option)
            item = QListWidgetItem(self._icon(option.image_path), label)
            item.setData(Qt.UserRole, option)
            item.setToolTip(label)
            item.setSizeHint(QSize(1, 64))
            picker.choices.addItem(item)
        picker.count.setText(self._t('{p0} 个结果', p0=len(matches)) if matches else self._t('没有匹配结果，请修改关键词。'))
        if picker.choices.count():
            picker.choices.setCurrentRow(0)

    def _picker_return(self, button):
        item = button.picker.choices.currentItem()
        if item is not None:
            self._picker_selected(button, item)

    def _picker_selected(self, button, item):
        button.picker.menu.close()
        option = item.data(Qt.UserRole)
        if button.picker.kind == 'character':
            self._character_changed(button.picker.slot, option)
        else:
            self._ar_changed(button.picker.slot, option)

    def _ensure_initialized(self):
        if self._initialized:
            return
        self._initialized = True
        root = self._bundle_root if self.context is not None else self._resource_root
        try:
            self.catalog = ResourceCatalog.from_root(root, translate=self._t) if root is not None else None
        except (CatalogError, OSError, ValueError) as error:
            self.catalog = None
            self.status_label.setText(str(error))
        if self.catalog is not None:
            self.resource_label.setText(self._t('当前资源：{p0} 个角色卡面，{p1} 张 AR', p0=len(self.catalog.characters), p1=len(self.catalog.ars)))
            self.resource_label.setToolTip(str(root))
        else:
            self.resource_label.setText(self._t('当前资源包没有可用的角色索引。已有配置内容会保留。'))
        self._refresh_config_files()
        self._sync_ui()

    def _character_option(self, info):
        if not info:
            return None
        option = self.catalog.find_character(info['name'], info.get('id'), info.get('element')) if self.catalog else None
        if option is not None:
            return option
        variant = int(info['id']) if info.get('id') is not None else None
        return CharacterOption(info['name'], variant, info.get('element'), None, '', None, indexed=False)

    def _ar_option(self, info):
        key = info.get('AR') if info else None
        if not key:
            return None
        option = self.catalog.find_ar(key) if self.catalog else None
        return option or AROption(key, indexed=False)

    def _community_changed(self, key):
        if key == self.document.community:
            return
        try:
            self._assert_scope()
            self.document.set_community(key)
            self._changed()
        except ValidationError as error:
            self.status_label.setText(str(error))
            self._sync_ui()

    def _sync_ui(self):
        self._updating = True
        try:
            count, support = self.document.member_count, self.document.support_slot
            self.support_combo.clear()
            self.support_combo.addItem(self._t('未选择'), userData=None)
            for slot in range(2, count + 1):
                option = self._character_option(self.document.get_slot(slot))
                self.support_combo.addItem(f'{slot} · {option.name}', icon=self._icon(option.image_path), userData=slot)
                if support is None and option.variant_id is None and hasattr(self.support_combo, 'setItemEnabled'):
                    self.support_combo.setItemEnabled(self.support_combo.count() - 1, False)
            self.support_combo.setCurrentIndex(self.support_combo.findData(support))
            self.support_combo.setEnabled(count >= 2)
            for row in self.rows:
                info = self.document.get_slot(row.slot)
                option, ar = self._character_option(info), self._ar_option(info)
                if row.slot == 1:
                    role_text = self._t('队长')
                elif row.slot == support:
                    role_text = self._t('助战·候补') if row.slot >= 5 else self._t('助战')
                else:
                    role_text = self._t('候补') if row.slot >= 5 else self._t('队员')
                row.role_label.setText(role_text)
                self._set_picker_display(
                    row.character_combo, self._option_label(option) if option else self._t('选择角色'),
                    option.image_path if option else None,
                )
                if option is None:
                    row.character_combo.setToolTip(self._t('选择角色，可按英文名筛选。'))
                row.character_combo.setEnabled(row.slot <= min(count + 1, 6) and not self._scope_blocked)
                self._set_picker_display(
                    row.ar_combo, self._option_label(ar) if ar else self._t('未指定 AR'),
                    ar.image_path if ar else None,
                )
                row.ar_combo.setEnabled(info is not None and not self._scope_blocked)
                row.up_button.setEnabled(
                    info is not None and row.slot > 1
                    and not (row.slot == 2 and support == 2) and not self._scope_blocked)
                row.down_button.setEnabled(
                    info is not None and row.slot < count
                    and not (row.slot == 1 and support == 2) and not self._scope_blocked)
                row.remove_button.setEnabled(info is not None and not self._scope_blocked)
            self.team_card.setEnabled(not self._scope_blocked and self.data_dir is not None)
            self.combat_card.setEnabled(self.team_card.isEnabled())
            self.guild_picker.refresh()
            self.support_filters.refresh()
            self.combat_card.refresh()
            self._refresh_file_label()
        finally:
            self._updating = False

    def _refresh_file_label(self):
        source = self.document.source_path
        text = source.name if source is not None else self._t('新配置（尚未保存）')
        self.file_label.setText((self._t('● 未保存修改 ·') + ' ' if self._dirty else '') + text)
        self.file_label.setToolTip(str(source or self.data_dir or self._t('尚未绑定资源包')))

    def _mark_dirty(self):
        self._dirty = True
        self.status_label.clear()
        self._refresh_file_label()

    def _changed(self, *, team_changed=True):
        self._mark_dirty()
        if team_changed:
            self._sync_ui()
        else:
            self.combat_card.refresh()

    def _character_changed(self, slot, option):
        if self._updating:
            return
        if option is None:
            self._remove_character(slot)
            return
        try:
            self._assert_scope()
            state = self._operation_state()
            current = self._character_option(self.document.get_slot(slot))
            if current is not None and current.key == option.key:
                return
            if slot == self.document.support_slot:
                if option.variant_id is None:
                    raise ValidationError(self._t('当前助战接口不支持低星角色，请选择带卡面编号的角色。'))
                if not self._confirm_support_replacement(self.document.support_extra_fields()):
                    return
            self._check_operation(state)
            self._assert_scope()
            self.document.set_character(
                slot, option.name, option.variant_id,
                option.element if option.variant_id is None else None,
            )
            self._changed()
        except (OSError, ValueError) as error:
            self.status_label.setText(str(error))
            self._sync_ui()

    def _ar_changed(self, slot, option):
        if self._updating:
            return
        try:
            self._assert_scope()
            self.document.set_ar(slot, option.key if option else None)
            self._changed()
        except (OSError, ValueError) as error:
            self.status_label.setText(str(error))
            self._sync_ui()

    def _support_changed(self, index):
        if self._updating or index < 0:
            return
        try:
            self._assert_scope()
            state = self._operation_state()
            slot = self.support_combo.itemData(index)
            if slot == self.document.support_slot:
                return
            if self.document.support_slot is None and slot is not None:
                info = self.document.get_slot(slot)
                if info.get('element'):
                    raise ValidationError(self._t('当前助战接口不支持低星角色。'))
                if not self._confirm_support_replacement(self.document.support_extra_fields(slot), self._t('指定助战')):
                    self._sync_ui()
                    return
            self._check_operation(state)
            self._assert_scope()
            self.document.set_support_slot(slot)
            self._changed()
        except (OSError, ValueError) as error:
            self.status_label.setText(str(error))
            self._sync_ui()

    def _reorder_character(self, source, target):
        try:
            self._assert_scope()
            self.document.reorder_slot(source, target)
            self._changed()
        except (OSError, ValueError) as error:
            self.status_label.setText(str(error))
            self._sync_ui()

    def _choose_new_leader(self):
        candidates = [slot for slot in range(2, self.document.member_count + 1)
                      if slot != self.document.support_slot]
        if not candidates:
            self._show_error(self._t('无法删除队长'), self._t('队伍中没有其他自有角色，请先添加一名自有角色。'))
            return None
        dialog = MessageBoxBase(self.window())
        dialog.viewLayout.addWidget(SubtitleLabel(self._t('选择新队长'), dialog))
        hint = BodyLabel(self._t('删除原队长前，请从其余自有角色中选择新队长。编号为调整前的队伍编号。'), dialog)
        hint.setWordWrap(True)
        dialog.viewLayout.addWidget(hint)
        choices = ListWidget(dialog)
        choices.setIconSize(QSize(48, 48))
        choices.setMinimumSize(460, min(320, 70 * len(candidates)))
        for slot in candidates:
            option = self._character_option(self.document.get_slot(slot))
            item = QListWidgetItem(self._icon(option.image_path), self._t('原第 {p0} 位 · {p1}', p0=slot, p1=option.label))
            item.setData(Qt.UserRole, slot)
            item.setSizeHint(QSize(1, 64))
            choices.addItem(item)
        dialog.viewLayout.addWidget(choices)
        dialog.yesButton.setText(self._t('确定并删除原队长'))
        dialog.yesButton.setEnabled(False)
        choices.currentItemChanged.connect(lambda current, _previous: dialog.yesButton.setEnabled(current is not None))
        dialog.cancelButton.setText(self._t('取消'))
        if dialog.exec():
            return choices.currentItem().data(Qt.UserRole)
        return None

    def _remove_character(self, slot):
        try:
            self._assert_scope()
            state = self._operation_state()
            new_leader = None
            if slot == 1 and self.document.support_slot == 2:
                new_leader = self._choose_new_leader()
                if new_leader is None:
                    return False
            self._check_operation(state)
            self._assert_scope()
            self.document.remove_character(slot, new_leader_slot=new_leader)
            self._changed()
            return True
        except (OSError, ValueError) as error:
            self.status_label.setText(str(error))
            self._sync_ui()
            return False

    def _confirm_support_replacement(self, fields, reason=None):
        if not fields:
            return True
        reason = reason or self._t('更换助战')
        message = (self._t('此操作将清除原成员的以下附加条件：')
                   + '\n' + '、'.join(fields) + '\n' + self._t('是否继续？'))
        dialog = MessageBox(reason, message, self.window())
        dialog.yesButton.setText(self._t('清除条件并继续'))
        dialog.cancelButton.setText(self._t('取消'))
        return bool(dialog.exec())

    def _confirm_scripted(self, phase, document=None):
        document = document or self.document
        if not document.combat.read_only_reason:
            return True
        dialog = MessageBox(self._t('战斗脚本提醒'), document.combat.read_only_reason, self.window())
        dialog.yesButton.setText(self._t('仍然打开') if phase == 'open' else self._t('仍然保存'))
        dialog.cancelButton.setText(self._t('取消'))
        return bool(dialog.exec())

    def _show_error(self, title, message):
        self.status_label.setText(message)
        dialog = MessageBox(title, message, self.window())
        dialog.yesButton.setText(self._t('知道了'))
        dialog.cancelButton.hide()
        dialog.exec()

    def _confirm_discard(self):
        if not self._dirty:
            return True
        dialog = MessageBoxBase(self.window())
        dialog.viewLayout.addWidget(SubtitleLabel(self._t('尚有未保存修改'), dialog))
        dialog.viewLayout.addWidget(BodyLabel(self._t('是否先保存当前配置？'), dialog))
        dialog.yesButton.setText(self._t('保存'))
        dialog.cancelButton.setText(self._t('取消'))
        discard = PushButton(self._t('放弃修改'), dialog)
        dialog.buttonLayout.insertWidget(1, discard)
        choice = {'value': 'cancel'}
        dialog.yesButton.clicked.connect(lambda: choice.update(value='save'))
        discard.clicked.connect(lambda: (choice.update(value='discard'), dialog.accept()))
        dialog.exec()
        if choice['value'] == 'save':
            return self._save_clicked()
        return choice['value'] == 'discard'

    def _assert_scope(self):
        if self.data_dir is None:
            raise ValidationError(self._t('当前资源包不可用，无法读写编队配置。'))
        if self.context is not None and active_bundle_root(self.context) != self._bundle_root:
            raise ValidationError(self._t('资源包已切换。请切回原资源包保存，或放弃修改后打开当前资源包的配置。'))
        if self._scope_blocked:
            raise ValidationError(self._t('请先切回原资源包，或放弃修改后打开当前资源包的配置。'))

    def _check_path(self, path, directory=None):
        if directory is None:
            self._assert_scope()
            directory = self.data_dir
        if directory is None:
            raise ValidationError(self._t('当前没有可用的资源包。'))
        return ConfigDocument._scoped_path(Path(path).expanduser(), config_root=directory, translate=self._t)

    def _operation_state(self):
        active = active_bundle_root(self.context) if self.context is not None else None
        return self.document, self._bundle_root, self.data_dir, active

    def _check_operation(self, state):
        if self._operation_state() != state:
            raise ValidationError(self._t('确认期间资源包或当前配置已变化，已取消本次操作，请重新选择。'))

    def _refresh_config_files(self, *_):
        if not self._initialized:
            return
        try:
            paths = discover_config_files(self.data_dir)
        except OSError as error:
            self.status_label.setText(self._t('无法读取配置列表：{p0}', p0=error))
            return
        query = self.config_search.text().strip().casefold()
        self.config_combo.blockSignals(True)
        try:
            self.config_combo.clear()
            self.config_combo.setPlaceholderText(self._t('选择配置文件（包含子文件夹）'))
            for path in paths:
                label = path.relative_to(self.data_dir).as_posix()
                if query and query not in label.casefold():
                    continue
                self.config_combo.addItem(label, userData=path)
            source = self.document.source_path
            index = self.config_combo.findData(source) if source is not None else -1
            self.config_combo.setCurrentIndex(index)
            self.config_combo.setToolTip(self._t('配置目录：{p0}', p0=self.data_dir) if self.data_dir else self._t('当前资源包不可用'))
        finally:
            self.config_combo.blockSignals(False)

    def _config_selected(self, index):
        path = self.config_combo.itemData(index)
        if path is None:
            return
        try:
            self.load_file(path)
        except (OSError, ValueError) as error:
            self._show_error(self._t('无法打开配置'), str(error))
        finally:
            self._refresh_config_files()

    def new_document(self):
        if not self._confirm_discard():
            return False
        self._follow_context()
        self._ensure_initialized()
        self.document = ConfigDocument.new(translate=self._t)
        self._dirty = False
        self.status_label.clear()
        self._clear_picker_state()
        self._sync_ui()
        self._refresh_config_files()
        return True

    def load_file(self, path, check_unsaved=True):
        # Validate the candidate before asking to leave the current document.
        state = self._operation_state()
        changing_bundle = (self.context is not None
                           and active_bundle_root(self.context) != self._bundle_root)
        directory = default_config_dir(self.context) if changing_bundle else None
        if changing_bundle and directory is None:
            raise ValidationError(self._t('当前没有可用的资源包。'))
        candidate = ConfigDocument.load(self._check_path(path, directory=directory), translate=self._t)
        if not self._confirm_scripted('open', candidate):
            return False
        had_edits = check_unsaved and self._dirty
        if check_unsaved and not self._confirm_discard():
            return False
        self._check_operation(state)
        # Save (including Save As from a draft) can replace the file we just read.
        if had_edits and not self._dirty and self.document.source_path == candidate.source_path:
            candidate = self.document
        if changing_bundle:
            self._follow_context()
        self.document = candidate
        self._dirty = False
        self._ensure_initialized()
        self.status_label.setText(self._t('已打开配置。') if candidate.support_slot is not None else self._t('此配置尚未指定助战，请选择助战槽位后保存。'))
        self._clear_picker_state()
        self._sync_ui()
        self._refresh_config_files()
        return True

    def save_file(self, path):
        state = self._operation_state()
        path = self._check_path(path)
        errors = self.document.validate()
        if errors:
            raise ValidationError(errors)
        if not self._confirm_scripted('save'):
            return False
        self._check_operation(state)
        self._assert_scope()
        self.document.save(path, config_root=self.data_dir)
        self._dirty = False
        self.status_label.setText(self._t('已保存：{p0}', p0=path.name))
        self._refresh_file_label()
        self._refresh_config_files()
        return True

    def rename_file(self, path):
        self.document.rename(self._check_path(path), config_root=self.data_dir)
        self.status_label.setText(self._t('已重命名：{p0}', p0=self.document.source_path.name))
        self._refresh_file_label()
        self._refresh_config_files()
        return True

    def _open_clicked(self):
        directory = default_config_dir(self.context) if self.context is not None else self.data_dir
        if directory is None:
            self._show_error(self._t('无法打开配置'), self._t('当前没有可用的资源包。'))
            return False
        path, _ = QFileDialog.getOpenFileName(self, self._t('打开编队配置'), str(directory), 'JSON (*.json)')
        if not path:
            return False
        try:
            return self.load_file(path)
        except (OSError, ValueError) as error:
            self._show_error(self._t('无法打开配置'), str(error))
            return False

    def _save_clicked(self):
        if self.document.source_path is None:
            return self._save_as_clicked()
        try:
            return self.save_file(self.document.source_path)
        except (OSError, ValueError) as error:
            self._show_error(self._t('无法保存'), str(error))
            return False

    def _save_as_clicked(self):
        try:
            self._assert_scope()
            errors = self.document.validate()
            if errors:
                raise ValidationError(errors)
            self.data_dir.mkdir(parents=True, exist_ok=True)
            initial = self.document.source_path or self.data_dir / 'new_config.json'
            path, _ = QFileDialog.getSaveFileName(self, self._t('另存编队配置'), str(initial), 'JSON (*.json)')
            if not path:
                return False
            if not path.lower().endswith('.json'):
                path += '.json'
            return self.save_file(path)
        except (OSError, ValueError) as error:
            self._show_error(self._t('无法保存'), str(error))
            return False

    def _rename_clicked(self):
        source = self.document.source_path
        if source is None:
            return self._save_as_clicked()
        state = self._operation_state()
        dialog = MessageBoxBase(self.window())
        dialog.viewLayout.addWidget(SubtitleLabel(self._t('重命名配置'), dialog))
        dialog.widget.setMinimumWidth(400)
        dialog.viewLayout.addSpacing(10)
        dialog.viewLayout.addWidget(BodyLabel(self._t('新配置名称'), dialog))
        field = LineEdit(dialog)
        field.setText(source.stem)
        field.setClearButtonEnabled(True)
        field.selectAll()
        dialog.viewLayout.addWidget(field)
        field.setFocus()
        dialog.yesButton.setText(self._t('重命名'))
        dialog.cancelButton.setText(self._t('取消'))
        if not dialog.exec():
            return False
        name = field.text().strip()
        if not name:
            return False
        if name == source.stem or not name.lower().endswith('.json'):
            name += source.suffix
        try:
            self._check_operation(state)
            if '/' in name or '\\' in name:
                raise ValidationError(self._t('这里只填写文件名；如需更换子文件夹，请使用另存为。'))
            return self.rename_file(source.with_name(name))
        except (OSError, ValueError) as error:
            self._show_error(self._t('无法重命名'), str(error))
            return False

    def _clear_picker_state(self):
        self.guild_picker.popup.close()
        self.guild_picker.choices.clear()
        for row in self.rows:
            for button in (row.character_combo, row.ar_combo):
                picker = button.picker
                picker.menu.close()
                picker.options = []
                picker.search.clear()
                picker.choices.clear()

    def _bind_context(self):
        if self.context is None:
            return
        buses = [getattr(self.context.service_coordinator, 'signal_bus', None),
                 getattr(self.context, 'signal_bus', None)]
        seen = set()
        for bus in buses:
            signal = getattr(bus, 'config_changed', None)
            if signal is not None and id(bus) not in seen:
                signal.connect(self._on_context_changed)
                self._connections.append((signal, self._on_context_changed))
                seen.add(id(bus))

    def _follow_context(self):
        if self.context is None:
            return
        self._bundle_root = active_bundle_root(self.context)
        self.data_dir = default_config_dir(self.context)
        self._scope_blocked = False
        self.catalog = None
        self._icon_cache.clear()
        self._initialized = False

    def _on_context_changed(self, *_):
        root = active_bundle_root(self.context)
        if root == self._bundle_root:
            self._scope_blocked = False
            self._sync_ui()
            return
        if not self._dirty:
            was_initialized = self._initialized
            self._follow_context()
            self.document = ConfigDocument.new(translate=self._t)
            self._clear_picker_state()
            if was_initialized:
                self._ensure_initialized()
            self._sync_ui()
            return
        # The host has already changed bundle. Keep the old draft intact but
        # prevent it being saved to the newly selected game/resource directory.
        self._scope_blocked = True
        self.status_label.setText(self._t('资源包已切换，当前未保存的编辑内容仍保留。请切回原资源包保存，或新建／打开配置并放弃这些修改。'))
        self._sync_ui()

    def dispose(self):
        for signal, slot in self._connections:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._connections.clear()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._clear_picker_state()

    def showEvent(self, event):
        super().showEvent(event)
        self._filtered_window = self.window() if self.window() is not self else None
        self._ensure_initialized()

    def eventFilter(self, watched, event):
        if isinstance(watched, BodyLabel) and hasattr(watched, 'picker_button'):
            if event.type() in (QEvent.Resize, QEvent.FontChange):
                self._fit_picker_text(watched.picker_button)
        if watched is self._filtered_window and event.type() == QEvent.Close:
            if getattr(watched, '_shutdown_cleanup_completed', False) or getattr(watched, '_shutdown_cleanup_started', False):
                return False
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
    from app.common.__version__ import __version__
    from app.core.plugins.plugin_base import PluginBase, PluginMeta

    class ConfigEditorPlugin(PluginBase):
        meta = PluginMeta(
            plugin_id='mah.config_editor', name='$配置编辑器', version=__version__,
            description='$编辑队伍、初始站位和作战回合',
            icon='EDIT', i18n=_PLUGIN_I18N,
        )

        def __init__(self):
            self._ctx = None
            self._widget = None

        def on_load(self, ctx):
            self._ctx = ctx

        def create_widget(self, parent=None):
            if self._widget is None:
                self._widget = ConfigEditorWidget(parent, context=self._ctx)
            return self._widget

        def on_unload(self):
            if self._widget is not None:
                self._widget.dispose()
                self._widget.deleteLater()
                self._widget = None
            self._ctx = None

        def on_enable_changed(self, enabled):
            if self._widget is not None:
                self._widget.setEnabled(bool(enabled))

    return ConfigEditorPlugin()
