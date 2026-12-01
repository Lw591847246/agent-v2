"""PromptRenderer：Jinja2 模板加载 + 槽位渲染。模板与代码解耦。"""
import os
from typing import Any, Dict, Optional

try:
    from jinja2 import Environment, FileSystemLoader, StrictUndefined
except ImportError:
    Environment = None


class PromptRenderer:
    def __init__(self, template_dir: str, auto_reload: bool = True):
        if Environment is None:
            raise RuntimeError("需要安装 Jinja2：pip install jinja2")
        if not template_dir or not os.path.isdir(template_dir):
            raise RuntimeError("模板目录不存在: %s" % template_dir)
        self.template_dir = template_dir
        self.env = Environment(
            loader=FileSystemLoader(template_dir),
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
            auto_reload=auto_reload,
        )

    def render(self, template_name: str, context: Dict[str, Any]) -> str:
        tpl = self.env.get_template(template_name)
        return tpl.render(**context)