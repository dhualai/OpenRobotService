from pathlib import Path
import subprocess
import sys
import textwrap

import pytest


_LOGGING_MODULE = Path(__file__).resolve().parents[1] / "app" / "services" / "logging.py"


@pytest.mark.parametrize("cached_config", [False, True], ids=["new-config", "cached-config"])
@pytest.mark.parametrize(
    "initializing_package", [False, True], ids=["loaded-package", "initializing-package"]
)
def test_logging_setup_writes_during_package_initialization(
    tmp_path, cached_config, initializing_package
):
    script = textwrap.dedent(
        """
        from copy import deepcopy
        import importlib.util
        import json
        import logging
        from pathlib import Path
        import sys
        import types

        source_path = Path(sys.argv[1])
        workspace = Path(sys.argv[2])
        cached_config = sys.argv[3] == "True"
        initializing_package = sys.argv[4] == "True"

        app_package = types.ModuleType("app")
        app_package.__path__ = [str(source_path.parents[1])]
        services_package = types.ModuleType("app.services")
        services_package.__path__ = [str(source_path.parent)]
        sys.modules["app"] = app_package
        sys.modules["app.services"] = services_package
        if not initializing_package:
            app_package.services = services_package

        module_spec = importlib.util.spec_from_file_location(
            "app.services.logging", source_path
        )
        logging_module = importlib.util.module_from_spec(module_spec)
        sys.modules[module_spec.name] = logging_module
        module_spec.loader.exec_module(logging_module)
        services_package.logging = logging_module
        logging_module.__file__ = str(workspace / "app" / "services" / "logging.py")
        config_path = workspace / "logging_config.json"
        logging_module.LOG_CONFIG_PATH = str(config_path)

        if cached_config:
            config = deepcopy(logging_module.DEFAULT_LOG_CONFIG)
            config["handlers"]["file"]["filename"] = "/old-deployment/backend.log"
            config["handlers"]["file"]["backupCount"] = 3
            config["formatters"]["standard"]["format"] = "%(levelname)s|%(message)s"
            config_path.write_text(json.dumps(config), encoding="utf-8")

        for setup_index in range(2):
            if not cached_config and config_path.exists():
                config_path.unlink()
            logger = logging_module.setup_logging()
            file_handlers = [
                handler for handler in logger.handlers
                if isinstance(handler, logging_module._WindowsSafeRotatingHandler)
            ]
            assert len(file_handlers) == 1
            file_handler = file_handlers[0]
            assert Path(file_handler.baseFilename) == workspace / "logs" / "backend.log"
            assert file_handler.backupCount == (3 if cached_config else 7)
            assert file_handler.when == "MIDNIGHT"
            assert file_handler.interval == 86400
            logger.info("logging-regression-%s", setup_index)
            file_handler.flush()
            json.loads(config_path.read_text(encoding="utf-8"))

        logging.shutdown()
        log_text = (workspace / "logs" / "backend.log").read_text(encoding="utf-8")
        assert "logging-regression-0" in log_text
        assert "logging-regression-1" in log_text
        if cached_config:
            assert "INFO|logging-regression-0" in log_text
        """
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(_LOGGING_MODULE),
            str(tmp_path),
            str(cached_config),
            str(initializing_package),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
