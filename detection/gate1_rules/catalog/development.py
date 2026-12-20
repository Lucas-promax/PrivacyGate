"""代码托管、构建、包仓库。"""
# 定义代码托管、持续集成和软件包仓库的凭据规则。
from ..schema import token as t, assignment as a

RULES = tuple(
    t('github_' + name, 'GITHUB_' + name.upper(), prefix + r'_[A-Za-z0-9_]{36}', prefix + '_' + 'Ab12' * 9)
    for name, prefix in [('pat', 'ghp'), ('oauth', 'gho'), ('user', 'ghu'), ('server', 'ghs'), ('refresh', 'ghr')]
) + (
    t('github_fine_grained', 'GITHUB_FINE_GRAINED_PAT', r'github_pat_[A-Za-z0-9_]{82}', 'github_pat_' + 'a' * 82),
) + tuple(
    t('gitlab_' + name, 'GITLAB_' + name.upper(), prefix + r'-[A-Za-z0-9_-]{20,50}', prefix + '-' + 'Ab12' * 5)
    for name, prefix in [('pat', 'glpat'), ('deploy', 'gldt'), ('feed', 'glft'), ('oauth', 'glsoat'), ('runner', 'glrt')]
) + (
    t('gitlab_runner_registration', 'GITLAB_RUNNER_REGISTRATION', r'GR1348941[A-Za-z0-9_-]{20,50}', 'GR1348941' + 'a' * 20),
    t('gitlab_ci', 'GITLAB_CI_TOKEN', r'glcbt-(?:[0-9a-fA-F]{2}_)?[A-Za-z0-9_-]{20,50}', 'glcbt-ab_' + 'a' * 20),
    t('gitlab_incoming_mail', 'GITLAB_INCOMING_MAIL_TOKEN', r'glimt-[A-Za-z0-9_-]{25}', 'glimt-' + 'a' * 25),
    t('gitlab_trigger', 'GITLAB_TRIGGER_TOKEN', r'glptt-[A-Za-z0-9_-]{40}', 'glptt-' + 'a' * 40),
    t('gitlab_agent', 'GITLAB_AGENT_TOKEN', r'glagent-[A-Za-z0-9_-]{50,1024}', 'glagent-' + 'a' * 50),
    t('gitlab_oauth_secret', 'GITLAB_OAUTH_SECRET', r'gloas-[A-Za-z0-9_-]{64}', 'gloas-' + 'a' * 64),
    t('artifactory_api', 'ARTIFACTORY_API_KEY', r'AKC[A-Za-z0-9]{10,256}', 'AKC' + 'Ab12' * 4),
    t('artifactory_password', 'ARTIFACTORY_ENCRYPTED_PASSWORD', r'AP[0-9A-F][A-Za-z0-9]{8,256}', 'AP6' + 'Ab12' * 4),
    t('npm_token', 'NPM_TOKEN', r'npm_[A-Za-z0-9]{36}', 'npm_' + 'Ab12' * 9),
    a('npm_legacy_token', 'NPM_LEGACY_TOKEN', r'_authToken', r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', '//registry.npmjs.org/:_authToken=12345678-abcd-abcd-abcd-123456789abc', '12345678-abcd-abcd-abcd-123456789abc'),
    t('pypi_token', 'PYPI_TOKEN', r'pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{70,2048}', 'pypi-AgEIcHlwaS5vcmc' + 'a' * 70),
    t('pypi_test_token', 'PYPI_TEST_TOKEN', r'pypi-AgENdGVzdC5weXBpLm9yZw[A-Za-z0-9_-]{70,2048}', 'pypi-AgENdGVzdC5weXBpLm9yZw' + 'a' * 70),
)

# npmrc 的未知/截断格式保留为可疑项，不混同已知 npm_ 固定长度格式。
RULES += (
    a('npmrc_auth_candidate', 'NPMRC_AUTH_CANDIDATE', r'//[A-Za-z0-9.-]+(?::[0-9]{1,5})?/[^\s]*:_authToken', r'[A-Za-z0-9_-]{8,2048}', '//registry.npmjs.org/:_authToken=npm_synthetic', 'npm_synthetic'),
)
