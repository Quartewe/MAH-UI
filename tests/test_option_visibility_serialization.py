import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget

from app.view.task_interface.components.Option_Framework.items.combobox import (
    ComboBoxOptionItem,
)
from app.view.task_interface.components.Option_Framework.items.checkbox import (
    CheckBoxOptionItem,
)
from app.view.task_interface.components.Option_Framework.items.switch import (
    SwitchOptionItem,
)
from app.core.utils.option_binding import (
    BINDING_ACTIVE_KEY,
    get_active_target_entry,
)
from app.core.utils.pipeline_helper import get_pipeline_override_from_task_option
from app.view.task_interface.components.Option_Framework.OptionFormWidget import (
    OptionFormWidget,
)


class OptionVisibilitySerializationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_active_nested_option_stays_active_when_parent_page_is_hidden(self) -> None:
        page = QWidget()
        selector = ComboBoxOptionItem(
            "json_load",
            {
                "type": "select",
                "label": "JSON load",
                "options": [
                    {"name": "custom", "label": "Custom"},
                ],
                "children": {
                    "custom": {
                        "name": "select_support",
                        "type": "select",
                        "label": "Select support",
                        "options": [
                            {"name": "from_json", "label": "From JSON"},
                        ],
                        "children": {
                            "from_json": {
                                "name": "select_json_support",
                                "type": "input",
                                "inputs": [
                                    {
                                        "name": "support_file",
                                        "label": "File name",
                                        "default": "default.json",
                                    }
                                ],
                            }
                        },
                    }
                },
            },
            page,
        )

        selector.set_value("custom")
        support_selector = selector.get_child_widgets_for_value("custom")[0]
        support_selector.set_value("from_json")
        support_input = support_selector.get_child_widgets_for_value("from_json")[0]
        support_input.set_value({"support_file": "default.json"})

        page.hide()
        self.assertFalse(support_selector.isVisible())
        self.assertFalse(support_input.isVisible())

        saved = selector.get_option()
        support_saved = saved["children"]["select_support"]

        self.assertNotIn("hidden", support_saved)
        self.assertEqual(
            support_saved["children"]["select_json_support"],
            {"support_file": "default.json"},
        )

    def test_active_switch_and_checkbox_children_ignore_parent_visibility(self) -> None:
        page = QWidget()
        child_config = {
            "name": "child_input",
            "type": "input",
            "inputs": [
                {
                    "name": "file",
                    "label": "File",
                    "default": "default.json",
                }
            ],
        }
        option_items = [
            (
                SwitchOptionItem(
                    "switch_parent",
                    {
                        "type": "switch",
                        "label": "Switch",
                        "children": {"Yes": child_config},
                    },
                    page,
                ),
                "Yes",
            ),
            (
                CheckBoxOptionItem(
                    "checkbox_parent",
                    {
                        "type": "checkbox",
                        "label": "Checkbox",
                        "cases": [{"name": "enabled", "label": "Enabled"}],
                        "children": {"enabled": child_config},
                    },
                    page,
                ),
                ["enabled"],
            ),
        ]

        page.hide()
        for option_item, selected_value in option_items:
            with self.subTest(option_type=option_item.config_type):
                option_item.set_value(selected_value)
                child = option_item.get_child_widgets_for_value(
                    selected_value[0]
                    if isinstance(selected_value, list)
                    else selected_value
                )[0]
                self.assertFalse(child.isVisible())
                self.assertEqual(
                    option_item.get_option()["children"]["child_input"],
                    {"file": "default.json"},
                )

    def test_active_case_recovers_from_stale_hidden_marker(self) -> None:
        interface = {
            "option": {
                "json_load": {
                    "type": "select",
                    "cases": [
                        {"name": "custom", "option": ["select_support"]},
                    ],
                },
                "select_support": {
                    "type": "select",
                    "cases": [
                        {"name": "from_json", "option": ["select_json_support"]},
                        {"name": "manual", "option": ["manual_support"]},
                    ],
                },
                "select_json_support": {
                    "type": "input",
                    "inputs": [
                        {
                            "name": "support_file",
                            "pipeline_type": "string",
                        }
                    ],
                    "pipeline_override": {
                        "Global.AutoCombat.SelectSupport": {
                            "action": {
                                "param": {
                                    "custom_action_param": "{support_file}",
                                }
                            }
                        }
                    },
                },
                "manual_support": {
                    "type": "input",
                    "inputs": [
                        {
                            "name": "name",
                            "pipeline_type": "string",
                        }
                    ],
                    "pipeline_override": {
                        "Global.AutoCombat.SelectSupport": {
                            "action": {
                                "param": {
                                    "custom_action_param": "{name}",
                                }
                            }
                        }
                    },
                },
            }
        }
        task_options = {
            "json_load": {
                "value": "custom",
                "children": {
                    "select_support": {
                        "value": "from_json",
                        "children": {
                            "select_json_support": {
                                "value": {"support_file": "default.json"},
                                "hidden": True,
                            },
                            "manual_support": {
                                "value": {"name": "must-not-win"},
                            },
                        },
                    }
                },
            }
        }

        override = get_pipeline_override_from_task_option(interface, task_options)

        self.assertEqual(
            override["Global.AutoCombat.SelectSupport"]["action"]["param"][
                "custom_action_param"
            ],
            "default.json",
        )

    def test_bound_input_clear_replaces_stale_wrapped_value(self) -> None:
        field_name = "combat_file"
        form_structure = {
            "stage": {
                "type": "select",
                "label": "Stage",
                "options": [{"name": "stage-a", "label": "Stage A"}],
            },
            "json_load": {
                "type": "select",
                "label": "JSON load",
                "binding": ["stage"],
                "options": [{"name": "custom", "label": "Custom"}],
                "children": {
                    "custom": {
                        "name": "select_combat_list",
                        "type": "input",
                        "label": "Combat list",
                        "inputs": [
                            {
                                "name": field_name,
                                "label": "File name",
                                "default": "",
                            }
                        ],
                    }
                },
            },
        }
        config = {
            "stage": [
                {
                    "value": "stage-a",
                    "json_load": {
                        "value": "custom",
                        "children": {
                            "select_combat_list": {
                                "value": {field_name: "default.json"}
                            }
                        },
                    },
                    "unrelated": {"keep": True},
                }
            ],
            BINDING_ACTIVE_KEY: {"stage": "stage-a"},
        }

        form = OptionFormWidget()
        form.build_from_structure(form_structure, config)
        json_load = form.option_items["json_load"]
        combat_list = next(
            child
            for child in json_load.child_options.values()
            if child.config.get("name") == "select_combat_list"
        )
        self.assertEqual(combat_list.current_value[field_name], "default.json")

        combat_list.set_value({field_name: ""})
        saved = form.get_options()
        active_entry = get_active_target_entry(saved, "stage")

        self.assertIsNotNone(active_entry)
        self.assertEqual(
            active_entry["json_load"]["children"]["select_combat_list"],
            {field_name: ""},
        )
        self.assertEqual(active_entry["unrelated"], {"keep": True})

        reloaded_form = OptionFormWidget()
        reloaded_form.build_from_structure(form_structure, saved)
        reloaded_json_load = reloaded_form.option_items["json_load"]
        reloaded_combat_list = next(
            child
            for child in reloaded_json_load.child_options.values()
            if child.config.get("name") == "select_combat_list"
        )
        self.assertEqual(reloaded_combat_list.current_value[field_name], "")

    def test_input_override_prefers_direct_value_over_stale_wrapper(self) -> None:
        field_name = "combat_file"
        interface = {
            "option": {
                "select_combat_list": {
                    "type": "input",
                    "inputs": [
                        {
                            "name": field_name,
                            "pipeline_type": "string",
                        }
                    ],
                    "pipeline_override": {
                        "Global.AutoCombat": {
                            "action": {
                                "param": {
                                    "custom_action_param": f"{{{field_name}}}",
                                }
                            }
                        }
                    },
                }
            }
        }
        task_options = {
            "select_combat_list": {
                field_name: "",
                "value": {field_name: "default.json"},
            }
        }

        override = get_pipeline_override_from_task_option(interface, task_options)

        self.assertEqual(
            override["Global.AutoCombat"]["action"]["param"][
                "custom_action_param"
            ],
            "",
        )

if __name__ == "__main__":
    unittest.main()
