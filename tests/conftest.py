"""Keep mock build and flash data out of the operator's local archive."""
import pytest


@pytest.fixture(scope='session', autouse=True)
def isolated_firmware_storage(tmp_path_factory):
    with pytest.MonkeyPatch.context() as env:
        env.setenv('AIBOX_FIRMWARE_DIR', str(tmp_path_factory.mktemp('firmware-library')))
        yield
