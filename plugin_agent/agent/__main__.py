"""`python -m plugin_agent.agent` 等价于 `python -m plugin_agent.agent.cli`。"""
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
