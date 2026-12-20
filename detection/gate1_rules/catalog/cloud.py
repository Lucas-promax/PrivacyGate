"""云基础设施凭证：本地格式检测，不执行远程验证。"""
# 定义云平台访问密钥及相关凭据的匹配规则。
from ..schema import assignment as a, token as t

RULES = (
    t('aws_access_key', 'AWS_ACCESS_KEY_ID', r'(?:A3T[A-Z0-9]|ABIA|ACCA|AKIA|ASIA)[A-Z0-9]{16}', 'AKIA' + 'A1' * 8),
    a('aws_secret_key', 'AWS_SECRET_ACCESS_KEY', r'aws[_-]?(?:secret[_-]?(?:access[_-]?)?key|secret|password)', r'[A-Za-z0-9/+]{40}', 'AWS_SECRET_ACCESS_KEY="' + 'Ab9/' * 10 + '"', 'Ab9/' * 10),
    a('aws_session_token', 'AWS_SESSION_TOKEN', r'aws[_-]?session[_-]?token', r'[A-Za-z0-9/+=]{16,4096}', 'aws_session_token="' + 'Aa9/' * 20 + '"', 'Aa9/' * 20),
    a('azure_storage_key', 'AZURE_STORAGE_KEY', r'AccountKey', r'[A-Za-z0-9+/]{86}==', 'AccountKey=' + 'Ab' * 43 + '==;', 'Ab' * 43 + '=='),
    a('azure_sas_signature', 'AZURE_SAS_SIGNATURE', r'(?:[?&]|&amp;)sig', r'[A-Za-z0-9%+/=]{20,512}', '?sig=' + 'Ab9%2F' * 8 + '&sv=1', 'Ab9%2F' * 8),
    a('cloudant_key', 'CLOUDANT_CREDENTIAL', r'(?:cloudant|cl|clou)[_-]?(?:api[_-]?)?(?:key|pwd|pw|password|pass|token)', r'(?:[a-z0-9]{64}|[a-z]{24})', 'cloudant_password="' + 'ab' * 32 + '"', 'ab' * 32),
    a('ibm_cloud_iam', 'IBM_CLOUD_IAM_KEY', r'(?:ibm[_-]?(?:cloud[_-]?)?(?:iam[_-]?)?|cloud[_-]?iam[_-]?|iam[_-]?)(?:api[_-]?)?(?:key|password|token)', r'[A-Za-z0-9_-]{44}', 'ibm_cloud_iam_key="' + 'Ab9_' * 11 + '"', 'Ab9_' * 11),
    a('ibm_cos_hmac', 'IBM_COS_HMAC_SECRET', r'(?:(?:ibm[_-]?)?cos[_-]?(?:hmac[_-]?)?)?secret[_-]?(?:access[_-]?)?key', r'[a-f0-9]{48}', 'ibm_cos_hmac_secret_access_key="' + 'ab' * 24 + '"', 'ab' * 24),
    a('softlayer_key', 'SOFTLAYER_API_KEY', r'(?:softlayer|sl)[_-]?(?:api[_-]?)?(?:key|pwd|password|pass|token)', r'[a-z0-9]{64}', 'softlayer_api_key="' + 'ab' * 32 + '"', 'ab' * 32),
    t('google_api_key', 'GOOGLE_API_KEY', r'AIza[A-Za-z0-9_-]{35}', 'AIza' + 'a' * 35),
    t('google_oauth_token', 'GOOGLE_OAUTH_TOKEN', r'ya29\.[A-Za-z0-9_-]{20,2048}', 'ya29.' + 'Ab9_' * 8, suspected=True),
    t('alibaba_access_key', 'ALIBABA_ACCESS_KEY_ID', r'LTAI[A-Za-z0-9]{12,20}', 'LTAI' + 'Ab12' * 5, suspected=True),
    t('tencent_secret_id', 'TENCENT_SECRET_ID', r'AKID[A-Za-z0-9]{32}', 'AKID' + 'Ab12' * 8, suspected=True),
    a('alibaba_secret', 'ALIBABA_SECRET_KEY', r'(?:aliyun|alibaba)[_-]?(?:access[_-]?)?(?:key[_-]?)?secret', r'[A-Za-z0-9]{30}', 'aliyun_access_key_secret="' + 'Ab1' * 10 + '"', 'Ab1' * 10),
    a('tencent_secret', 'TENCENT_SECRET_KEY', r'tencent[_-]?secret[_-]?key', r'[A-Za-z0-9]{32}', 'tencent_secret_key="' + 'Ab12' * 8 + '"', 'Ab12' * 8),
)
