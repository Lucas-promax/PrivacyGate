"""Local scenarios shared by deterministic generation and prompt export."""
# 定义用于合成隐私实体测试样本的场景模板。

SINGLE = {
    "zh": {
        "person": (
            "公开讲座的文字稿里，{0}回答了最后一个问题。",
            "我翻到目录末尾，看到作者一栏写的是{0}。",
            "资料卡｜姓名：{0}｜来源：公开资料。",
            "主持人请{0}先介绍一下今天的讨论主题。",
        ),
        "organization": (
            "这份公开报告把{0}列为参与机构之一。",
            "会务名单已经更新，{0}的展位排在入口附近。",
            "我在{0}的官网上看到了这份公开公告。",
            "来源机构：{0}\n资料状态：可公开查阅。",
        ),
        "place": (
            "地图把{0}放在旅行路线的最后一站。",
            "从{0}回来以后，我们才开始整理沿途的照片。",
            "地区：{0}\n备注：路线已确认。",
            "导览册上关于{0}的那几页比我预想的详细。",
        ),
        "address": (
            "物品先送到{0}，到了之后放在接待处。",
            "邮寄地址：{0}\n备注：请使用普通快递。",
            "我核对了表格，里面登记的地点是{0}。",
            "如果需要取件，请到{0}，时间另行确认。",
        ),
        "formal_name": (
            "简报把这项工作正式命名为「{0}」。",
            "会议纪要里提到，{0}的首轮验收已经完成。",
            "项目名称：{0}\n当前阶段：准备验收。",
            "上次复盘忘了记录{0}的进度，这次补上。",
        ),
        "codename": (
            "讨论中仍沿用项目代号「{0}」，正式名称稍后公布。",
            "给这个开发项目留一个代号，评审会上定的是{0}。",
            "项目代号：{0}\n状态：待评审。",
            "版本库里的说明把这一阶段的项目称作「{0}」。",
        ),
        "product": (
            "评测文档用了一整节来介绍{0}的新功能。",
            "我先用{0}打开附件，再把结果导出。",
            "产品：{0}\n反馈：导出入口可以更明显。",
            "更新之前，我把{0}的常用设置记了下来。",
        ),
    },
    "en": {
        "person": (
            "{0} took the last question in the published panel transcript.",
            "I checked the byline again. It gave the author as {0}.",
            "Name: {0}\nSource: public reference.",
            "The host invited {0} to introduce the topic before the discussion.",
        ),
        "organization": (
            "The report listed {0} among the participating organizations.",
            "{0} will have a booth near the entrance, according to the published schedule.",
            "I found the announcement on the official website of {0}.",
            "Source organization: {0}\nAccess: public.",
        ),
        "place": (
            "Our route ends in {0}; we'll sort the photos when we get back.",
            "How much time should we leave for {0} on the itinerary?",
            "Region: {0}\nRoute: confirmed.",
            "The last few pages of the guide cover {0} in more detail.",
        ),
        "address": (
            "Drop the parcel off at {0} and leave it with reception.",
            "Delivery address: {0}\nInstructions: standard shipping.",
            "The form still shows {0} as the collection address.",
            "Can you meet the courier at {0} when the pickup is confirmed?",
        ),
        "formal_name": (
            "The briefing gives the initiative the formal name {0}.",
            "The minutes say {0} has completed its first review.",
            "Project name: {0}\nStage: awaiting sign-off.",
            "Could you add an update on {0} to the project review?",
        ),
        "codename": (
            "The team is still using {0} as the project codename.",
            "We settled on '{0}' as the codename during the review.",
            "Codename: {0}\nStage: draft.",
            "The repository notes refer to the project as {0}.",
        ),
        "product": (
            "The review has an entire section on the new features in {0}.",
            "I opened the attachment in {0} and exported a copy.",
            "Product: {0}\nFeedback: the export control is hard to find.",
            "Before updating {0}, I wrote down the settings I use most.",
        ),
    },
}

MULTI = {
    "zh": (
        (("person", "organization", "project"), "{0}代表{1}汇报了项目「{2}」的进度。"),
        (("organization", "location", "product"), "{0}在{1}的活动上展示了产品{2}。"),
        (("project", "person", "product"), "项目「{0}」的记录里，{1}建议用{2}演示新功能。"),
        (("location.address", "person", "organization"), "请把材料送到{0}，由{1}签收，收件机构为{2}。"),
        (("product", "project", "organization"), "工具：{0}\n所属项目：{1}\n提交机构：{2}"),
        (("person", "location.place", "project.codename"), "{0}在{1}参加了评审，会上确定的项目代号是「{2}」。"),
    ),
    "en": (
        (("person", "organization", "project"), "{0} briefed the group on the project '{2}' on behalf of {1}."),
        (("organization", "location", "product"), "{1} was the venue for a demonstration of {2} by {0}."),
        (("project", "person", "product"), "In the notes for {0}, {1} suggested using {2} for the demo."),
        (("location.address", "person", "organization"), "Deliver the materials to {0}, for the attention of {1} at {2}."),
        (("product", "project", "organization"), "Tool: {0}\nProject: {1}\nSubmitting organization: {2}"),
        (("person", "location.place", "project.codename"), "At the review in {1}, {0} proposed {2} as the project codename."),
    ),
}

# Each contrast keeps the same surface and changes its contextual role.
CONTRASTS = (
    ("en", "jordan", ("person", "Jordan"), "{0} signed the visitor register and turned in the badge."),
    ("en", "jordan", ("location", "Jordan"), "The route crosses {0} before turning south."),
    ("en", "apple", ("organization", "Apple"), "{0} published an update on its developer website."),
    ("en", "apple", None, "Apple slices turn brown if you leave them out."),
    ("zh", "apple_zh", ("organization", "苹果"), "{0}在官网更新了开发者文档。"),
    ("zh", "apple_zh", None, "买来的苹果很酸，切成薄片更好吃。"),
    ("zh", "generic_system", ("project", "智能家居系统"), "本次立项的正式名称是「{0}」。"),
    ("zh", "generic_system", None, "他们装了一套智能家居系统来控制照明。"),
    ("zh", "polaris_zh", ("project", "北极星"), "这个内部项目采用「{0}」作为代号。"),
    ("zh", "polaris_zh", None, "夜里我们用北极星辨认方向。"),
    ("zh", "doubao", ("product", "豆包"), "我在{0}里试了语音输入功能。"),
    ("zh", "doubao", None, "蒸锅里还有一个豆包，凉了可以再热。"),
    ("en", "windows", ("product", "Windows"), "{0} installed an update during the restart."),
    ("en", "windows", None, "Windows on this floor open onto the courtyard."),
    ("en", "bluebird", ("project", "Bluebird"), "{0} is the codename assigned to this migration project."),
    ("en", "bluebird", None, "Bluebird sightings are rare at this time of year."),
    ("en", "phoenix", ("location", "Phoenix"), "The itinerary ends in {0}, where we return the rental car."),
    ("en", "phoenix", None, "Phoenix imagery appears on several pages of the mythology book."),
)

NEGATIVES = {
    "zh": (
        "请把上次会议的笔记归档，再发一句确认。",
        "这里的输入用来验证换行。\n下一行没有待提取字段。",
        "新版本的更新日志只有两条，第二条已经完成。",
        "设备暂时离线，等重连后再检查配置。",
        "提交记录里只有编号和状态，负责人一栏为空。",
        "有人问这个工具下周能否支持批量导出。",
        "把左边两项合并，然后删除重复的空行。",
        "我在车站等了半小时，最后决定改乘公交。",
        "材料都已签收，发件地址处填的是同上。",
        "可以先做一个数据看板，等需求明确了再起名。",
    ),
    "en": (
        "Please archive the notes from the last meeting and confirm when they are filed.",
        "The input has two lines.\nThe second line has no labelled field.",
        "The release notes contain two items, and the second one is complete.",
        "The device is offline; check the configuration after it reconnects.",
        "The record has an identifier and a status, but the owner field is blank.",
        "Someone asked whether the tool will support batch exports next week.",
        "Merge the first two items and then remove the extra blank lines.",
        "I waited at the station for half an hour before taking a bus.",
        "The parcel was received. The return address still says 'same as above'.",
        "Build a small dashboard first. We can name it after the requirements settle.",
    ),
}
