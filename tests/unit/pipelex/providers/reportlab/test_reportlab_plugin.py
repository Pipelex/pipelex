from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from pytest_mock import MockerFixture

from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.inference_backend_registry import InferenceFamily
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.providers.builtins import KERNEL_BUILTIN_PLUGINS
from pipelex.providers.reportlab.reportlab_pdf_renderer import ReportlabPdfWorker
from pipelex.providers.reportlab.reportlab_plugin import ReportlabDocGenPlugin
from tests.unit.pipelex.providers.reportlab.reportlab_test_helpers import reportlab_pdf_model

if TYPE_CHECKING:
    from pipelex.system.configuration.configs import PipelexConfig


def _registrar() -> PluginRegistrar:
    return PluginRegistrar(config=cast("PipelexConfig", SimpleNamespace(runtime=SimpleNamespace(plugins=SimpleNamespace(disabled=[])))))


class TestReportlabPlugin:
    def test_the_plugin_registers_the_reportlab_sdk_of_the_doc_gen_family(self) -> None:
        plugin = ReportlabDocGenPlugin()
        registrar = _registrar()
        plugin.register(registrar)
        assert plugin.name == "reportlab"
        assert plugin.targets_api == PLUGIN_API_VERSION
        assert list(registrar.inference_backends) == [(InferenceFamily.DOC_GEN, "reportlab")]

    def test_the_factory_builds_the_reportlab_worker(self, mocker: MockerFixture) -> None:
        registrar = _registrar()
        ReportlabDocGenPlugin().register(registrar)
        (make_worker,) = registrar.inference_backends.values()
        worker = make_worker(
            inference_model=reportlab_pdf_model(), backend=mocker.MagicMock(), sdk_clients=mocker.MagicMock(), reporting_delegate=None
        )
        assert isinstance(worker, ReportlabPdfWorker)
        assert worker.check_template(request=mocker.MagicMock()) == []

    def test_the_plugin_is_a_kernel_builtin(self) -> None:
        assert [plugin.name for plugin in KERNEL_BUILTIN_PLUGINS].count("reportlab") == 1
