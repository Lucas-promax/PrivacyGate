# Gate1 凭证与结构化 PII 检测

Gate1 用本地规则扫描文本。默认启用凭证、结构化 PII 和高熵规则。公网 IPv4 可单独启用。结果包含规则 ID、实体类型、状态与原文字符区间 `[start, end)`。默认输出省略命中的原文。

## 支持哪些类型

| 类型 | 当前覆盖 |
| --- | --- |
| 云平台凭证 | AWS Access Key、Secret 和会话令牌，Azure Storage Key 和 SAS，Google API Key 和 OAuth，阿里云、腾讯云、IBM Cloud、Cloudant、SoftLayer 凭证 |
| 开发平台凭证 | GitHub、GitLab、Artifactory、npm、PyPI 的访问令牌、部署凭证和相关配置 |
| 服务凭证 | Discord、Slack、Telegram、Twilio、Mailchimp、SendGrid、Stripe、Square、OpenAI 的密钥、令牌和 Webhook 等 |
| 通用凭证 | 代码及配置中的密码、Token、API Key、Secret、私钥字段，Basic/Bearer、JWT、连接串密码、PEM/PGP/SSH/PuTTY 私钥和高熵字符串 |
| 电话与手机号 | `PHONE`，支持带 `+` 的国际号码、有电话字段的 `00` 国际前缀及各地本地号码、中国大陆 11 位手机号、北美编号计划的常见分组格式。支持空格、连字符、括号区号和常见分机写法 |
| 身份证号 | `ID_NUMBER`，中国大陆 18 位居民身份证号，检查日历日期、顺序码和校验位 |
| 银行卡号 | `BANK_CARD`，识别 13–19 位连续或分组数字。裸号检查常见卡前缀和 Luhn，带明确银行卡字段的号码可作为可疑候选 |
| 邮箱 | `EMAIL`，常见 ASCII 邮箱，支持点分用户名、加号别名、多级域名和 Punycode 域名 |
| 车牌 | `LICENSE_PLATE`，中国大陆常见民用号牌及部分新能源号牌外形。出现明确车牌字段时也保留部分非标准外形供复核 |
| 网络标识 | `PUBLIC_IPV4`，可选的公网 IPv4 候选 |

国际号码规则在本地检查号码外形和长度，不按各国实时号段表验证号码。没有国际前缀和电话字段时，裸本地号码只走上表已有的特定格式。身份证规则不查证件登记库，银行卡规则不查发卡状态。规则命中表示符合格式或上下文，`suspected` 提醒调用方按场景判断。不同规则可以为同一区间提供各自的证据。

## 使用

在项目根目录运行：

```bash
conda_envs/gate/bin/python -B -m detection.gate1_rules --list-rules
conda_envs/gate/bin/python -B -m detection.gate1_rules config.yaml example.txt
conda_envs/gate/bin/python -B -m detection.gate1_rules --rule phone_international --rule email_address example.txt
conda_envs/gate/bin/python -B -m unittest discover -s detection/gate1_rules/tests
```

## 后续可补充的类型

- **护照号、居留证和其他国家身份证号**。优先选具有明确字段、国家范围或校验位的证件格式。
- **IBAN、银行账户号和 BIC/SWIFT**。IBAN 可做本地校验，普通账户号需要结合字段。
- **企业和税务标识**。例如统一社会信用代码、税号，适合使用长度和校验位。
- **设备与网络标识**。例如 MAC、IPv6 和设备序列号，按工作区策略启用。
- **分地区的本地电话号码和车牌**。工作区提供地区后，再用当地编号规则筛选，减少普通数字串误报。自由文本姓名和完整街道地址继续由实体模型处理。
