from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from simplhdl.__main__ import main
from simplhdl.api.v1 import Flow, FlowInfo, Generator, Parser
from simplhdl.plugin.generator import GeneratorBase

from tests.test_api_v1_diagnostics import install_plugins


@pytest.mark.parametrize("category", ["defines", "parameters", "generics", "plusargs"])
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.xfail(strict=True, reason="Escaped legacy setting aliases are not coordinated after failure")
def test_escaped_legacy_setting_alias_cannot_mutate_model_after_failure(tmp_path, monkeypatch, category, nested):
    failure_published = Event()
    state = {}
    outcomes = []

    class TestParser(Parser):
        def recognize(self, context, config, requested):
            return requested.resolve()

        def parse(self, context, config, project, spec_path):
            with project.edit():
                getattr(project, category)["shared"] = {"items": ["initial"]}

    class LegacyGenerator(GeneratorBase):
        priority = 100

        def run(self, flow):
            mapping = getattr(self.project, category)
            mapping["shared"] = {"items": ["initial", "synchronous"]}
            retained = mapping["shared"]["items"] if nested else mapping

            def worker():
                assert failure_published.wait(5)
                try:
                    if nested:
                        retained.append("after-failure")
                    else:
                        retained["late"] = {"items": ["after-failure"]}
                except Exception as exc:
                    return str(exc)
                return None

            state["worker"] = state["pool"].submit(worker)

    class FailingGenerator(Generator):
        priority = 50

        def run(self, context, config, project, flow, generator_dir):
            assert getattr(project, category)["shared"] == {"items": ["initial", "synchronous"]}
            try:
                with project.edit():
                    raise ValueError("abandon run")
            except ValueError:
                failure_published.set()
                error = state["worker"].result(timeout=5)
                outcomes.append((error, dict(getattr(project, category))))

    class TestFlow(Flow):
        def describe(self, context, config, project, build_dir):
            return FlowInfo(categories={"default"}, build_dir=build_dir)

        def run(self, context, config, project, info):
            pytest.fail("a failed edit must stop the flow")

    install_plugins(
        monkeypatch,
        tmp_path,
        {"parser": TestParser, "legacy": LegacyGenerator, "v1": FailingGenerator, "test": TestFlow},
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        state["pool"] = pool
        try:
            assert main() == 1
        finally:
            failure_published.set()
    assert len(outcomes) == 1
    error, settings = outcomes[0]
    if error is not None:
        assert error
    assert settings == {"shared": {"items": ["initial", "synchronous"]}}
