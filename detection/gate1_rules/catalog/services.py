"""通信、邮件、支付和 AI 服务凭证。"""
# 定义通信、邮件、支付和模型服务的凭据规则。
from ..schema import token as t

RULES = (
    t('discord_bot', 'DISCORD_BOT_TOKEN', r'[MNO][A-Za-z0-9_-]{23,25}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,38}', 'M' + 'a' * 23 + '.' + 'b' * 6 + '.' + 'c' * 27),
    t('discord_mfa', 'DISCORD_MFA_TOKEN', r'mfa\.[A-Za-z0-9_-]{84}', 'mfa.' + 'a' * 84),
    t('discord_webhook', 'DISCORD_WEBHOOK', r'https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/[0-9]{17,20}/[A-Za-z0-9_-]{60,100}', 'https://discord.com/api/webhooks/' + '1' * 18 + '/' + 'a' * 68),
    t('slack_token', 'SLACK_TOKEN', r'xox[abposr]-[A-Za-z0-9-]{10,200}', 'xoxb-1234567890-1234567890-abcdefghijklmnop'),
    t('slack_app_token', 'SLACK_APP_TOKEN', r'xapp-[0-9]-[A-Z0-9]+-[0-9]+-[a-f0-9]{32,64}', 'xapp-1-A12345-1234567890-' + 'a' * 32),
    t('slack_webhook', 'SLACK_WEBHOOK', r'https://hooks\.slack\.com/services/T[A-Za-z0-9_]+/B[A-Za-z0-9_]+/[A-Za-z0-9_]{16,64}', 'https://hooks.slack.com/services/T12345678/B12345678/' + 'a' * 24),
    t('telegram_token', 'TELEGRAM_BOT_TOKEN', r'[0-9]{8,10}:[A-Za-z0-9_-]{35}', '123456789:' + 'a' * 35),
    t('twilio_account', 'TWILIO_ACCOUNT_SID', r'AC[a-z0-9]{32}', 'AC' + 'ab' * 16, suspected=True),
    t('twilio_api_key', 'TWILIO_API_KEY_SID', r'SK[a-z0-9]{32}', 'SK' + 'ab' * 16, suspected=True),
    t('mailchimp_key', 'MAILCHIMP_API_KEY', r'[a-z0-9]{32}-us[0-9]{1,2}', 'ab' * 16 + '-us12'),
    t('sendgrid_key', 'SENDGRID_API_KEY', r'SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}', 'SG.' + 'a' * 22 + '.' + 'b' * 43),
    t('stripe_secret', 'STRIPE_SECRET_KEY', r'sk_(?:live|test)_[A-Za-z0-9]{24,200}', 'sk_live_' + 'a' * 24),
    t('stripe_restricted', 'STRIPE_RESTRICTED_KEY', r'rk_(?:live|test)_[A-Za-z0-9]{24,200}', 'rk_test_' + 'a' * 24),
    t('stripe_webhook', 'STRIPE_WEBHOOK_SECRET', r'whsec_[A-Za-z0-9]{24,128}', 'whsec_' + 'a' * 32),
    t('square_oauth', 'SQUARE_OAUTH_SECRET', r'sq0csp-[A-Za-z0-9_-]{43}', 'sq0csp-' + 'a' * 43),
    t('square_access', 'SQUARE_ACCESS_TOKEN', r'sq0atp-[A-Za-z0-9_-]{22,64}', 'sq0atp-' + 'a' * 22),
    t('openai_legacy', 'OPENAI_API_KEY', r'sk-[A-Za-z0-9]{20}T3BlbkFJ[A-Za-z0-9]{20}', 'sk-' + 'a' * 20 + 'T3BlbkFJ' + 'b' * 20),
    t('openai_key', 'OPENAI_STYLE_KEY', r'sk-(?:(?:proj|svcacct)-)?[A-Za-z0-9_-]{20,256}', 'sk-proj-' + 'Ab12' * 20, suspected=True),
)

from ..schema import Rule
RULES += (
    Rule('telegram_bot_url', 'TELEGRAM_BOT_TOKEN', r'https://api\.telegram\.org/bot(?P<value>[0-9]{8,10}:[A-Za-z0-9_-]{35})(?![A-Za-z0-9_-])', group='value', category='telegram',
         example='https://api.telegram.org/bot123456789:' + 'a' * 35 + '/getMe', expected='123456789:' + 'a' * 35),
)
