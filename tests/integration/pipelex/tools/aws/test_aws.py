import pytest

from pipelex.config import get_config
from pipelex.system.environment import any_env_var_is_placeholder, get_optional_env
from pipelex.tools.aws.aws_config import (
    AWS_ACCESS_KEY_ID_VAR_NAME,
    AWS_REGION_VAR_NAME,
    AWS_SECRET_ACCESS_KEY_VAR_NAME,
    AwsKeyMethod,
)

REQUIRED_ENV_VARS = [AWS_ACCESS_KEY_ID_VAR_NAME, AWS_SECRET_ACCESS_KEY_VAR_NAME, AWS_REGION_VAR_NAME]


# Not testing AwsKeyMethod.ENV because it's not supposed to work in the test environment.
# @pytest.fixture(params=list(AwsKeyMethod))
@pytest.fixture(params=[AwsKeyMethod.SECRET_PROVIDER])
def aws_key_method(request: pytest.FixtureRequest) -> AwsKeyMethod:
    assert isinstance(request.param, AwsKeyMethod)
    return request.param


# Runs in `make local-test`. A machine without AWS credentials skips; once they are set, a failed lookup fails.
@pytest.mark.gha_disabled
@pytest.mark.codex_disabled
def test_get_aws_access_keys(aws_key_method: AwsKeyMethod):
    missing_vars = [each_key for each_key in REQUIRED_ENV_VARS if not get_optional_env(each_key)]
    if missing_vars:
        pytest.skip(f"AWS credentials are not set: {missing_vars}")
    if any_env_var_is_placeholder(REQUIRED_ENV_VARS):
        pytest.skip(f"Some key(s) among {REQUIRED_ENV_VARS} are a placeholder")
    aws_config = get_config().runtime.aws
    aws_access_key_id, aws_secret_access_key, aws_region = aws_config.get_aws_access_keys_with_method(api_key_method=aws_key_method)
    assert aws_access_key_id
    assert aws_secret_access_key
    assert aws_region
