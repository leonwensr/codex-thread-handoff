# 本地校验与交接台账

Python 3.9+ 标准库。脚本不连接 Codex，不读聊天，不发送，不监听。它只对操作者已核实的结构化输入做检查。用户意图、授权原话、目标实况、文件真实性、机密内容、正文语义和实际回复均由调用方核验。不得凭示例填写“已确认”。

## 存放与运行

在同一台设备上，为需要相互核重的各会话指定同一个绝对路径的 SQLite 文件。先核对目录权限和项目索引。每个项目可将此路径记录在项目索引中。业务库在独立记录目录，禁止建在 Skill、临时工作副本或公共同步盘中。库中保存脱敏后的完整资料快照、内容摘要、许可位置、轮次及事件时间，未加密。不要输入凭据或原始私密内容。

除独立收件验算 verify 外，在 Skill 根目录调用 `python3 -B scripts/handoff.py 操作 台账绝对路径`。除 history 外从标准输入传一个 JSON 对象。程序只输出 JSON。只读台账时只调用 plan 或 history，不存在的库视作没有本地记录，不会据此推断目标历史为空。未核实历史时停止。reserve、update 和 import-ack 显式写入。表格摘要与库冲突时查原对话，不手改库。

## 首次预览示例

虚构的两端，仅演示结构。实际交接中，操作意图来自当前用户，确认主机和唯一对话 ID 后才填写 `verified_target`。尚无授权也能做范围预览。READY 不表示获准。

```json
{
  "project": "demo", "topic": "episode-review",
  "source": "local:research", "current": "local:research",
  "target": "local:production", "verified_target": "local:production",
  "kind": "memo", "intent": "now", "rev": 1,
  "safe": true, "conflict": false, "observed": "empty",
  "items": {
    "limit": {"type":"boundary","text":"只收件，用户明确继续后再讨论。","evidence":"决定 D1"},
    "end": {"type":"fact","text":"结尾仍是夜景。","evidence":"合剪 A 第 32 秒"},
    "opening": {"type":"proposal","text":"考虑同夜续接。","evidence":"评审 P1"}
  }
}
```

- `intent` 为 draft、hold、resume 时只报告相应模式，不预约。now 为拟现在发送。safe 仅在已完成隐私与必要性核查后为 true。conflict 为是否有阻塞本次交接的未裁定冲突。可以在不代替用户判断的前提下交接“待裁定”本身。
- 项目和主题用稳定键。两端格式为 hostId:threadId。items 输入本次完整、最小必要快照，键不能随措辞变化。类型可选 fact、decision、proposal、open、boundary、resource。所有要交接的结论、资料路径、许可范围说明、继续条件都要纳入条目。evidence 是脱敏证据位置。日期和查询时刻记入台账，避免无关变动造成伪增量。
- 版本 rev 和远端基准 observed.rev 都须为正整数。布尔值 `true`、浮点数 `1.0` 和字符串 `"1"` 均不能代替整数 `1`。hash 是对 items 按键排序、UTF-8、无多余空格、保留 Unicode 字面量的 JSON 计算 SHA-256。文本空格、类型及证据位置变化可能影响摘要。文件需区分版本时，把文件摘要放入对应条目。
- observed 取核验过的远端基准。确认无历史时填 empty。已发现本次交接重复可填 duplicate。后续用对象 `{"rev":1,"hash":"已确认的完整摘要"}`，不得把当前候选版冒充上一版。历史缺失或不可访问时不填。回执与描述对应但缺版本信息时先核对完整文本，无法复原则暂停。仅当已知旧交接完整快照和原轮次时，才可按下文迁移。
- 更新时提交完整新快照，撤销键从 items 移出，并在 withdraw 中逐项提供依据，例如 `{"opening":"用户决定 D2 取消此建议"}`。缺键不自动撤销。全量撤销仍需保留说明停止沿用的 boundary。新版默认返回 DELTA 的 add、change、withdraw。明确要全文才传 full=true，FULL 或 RESEND 的 add 存整个快照。重发同一已确认版使用 resend=true，须新授权。回退以新版本登记，并说明替代关系。
- 反馈用 kind=feedback、parent=原交接编号，互换来源和目标，current 为原收件方，核实 verified_target 为原来源。需共用台账、原件已 ACK，另核反馈基准，首次反馈为独立的第 1 版。以单独授权发回，重复反馈不会自动循环。

## 核准与记录

1. plan 返回 READY 时保留 binding、action、base、hash、mode 和 payload。结合 SKILL.md 的正文要求形成预览，严格按 payload 编写。binding 绑定结构化内容、目标、操作和前次尝试，不能证明实际发出的文字或授权真伪。
2. 在相同输入上增加 authorization 对象，字段为 origin（仅 current_user）、active（仍有效才填 true）、ref（当前用户授权的稳定轮次定位，不填凭证）、action 和 binding（逐字取本次 plan 输出）。action 可为 memo、feedback、resend 或 retry。对明确授权了多个独立事项的同一轮，用轮次加该项编号，禁止虚构新授权。只在实际授权范围内 reserve。事务内复算，返回 RESERVED 和 id 才得到一次占位。该 id 要写进备忘。工具异常、用户叫停或任一校验不通过时不得继续调用发送工具。
3. update 输入 id、target、state、evidence。证据填位置与已核事实，不记录原文凭据。按以下条件追加，不允许修改已终结尝试。
   
|状态|附加字段与判断|
|---|---|
|SUBMITTED|同一目标的 turn 和 matched_id。正常提交按调用与返回轮次配对，恢复时须在原消息核实交接编号。若不匹配，先查证|
|ACK|已有 SUBMITTED，原 turn 不变，核实该轮次明确回复收到才传 confirmed=true。它只表示收件|
|UNKNOWN|超时或结果不明。已有 turn 必须保留。核清原编号后先补 SUBMITTED，再核 ACK，绝不新开一次试探|
|FAILED|只有确定从未送达、无已知受理轮次时，才传 not_delivered=true，记录证据。已取得受理编号而结果有争议时停留在待核状态。重试须新许可|

4. history 以 events 顺序返回本地记录。只筛选当前项目必要项，不把整库发给其他对话。崩溃后遗留 RESERVED 时先按原编号查证。确认调用前取消可记 FAILED，不能证明则记 UNKNOWN。每次状态变化也在可读台账中续记，保留原行。
5. 旧版迁移仅在已核实原确认且用户允许独立落盘时用 import-ack。沿用 memo 快照结构，将 intent 设为 import，附 turn、confirmed=true、evidence、observed 的已核版本及快照摘要。只接受没有本地历史的交接线。生成内部编号，action 为 import，不补造旧授权或重新投递。若旧备忘没有摘要，需能对原文逐项复原并标明为事后计算，否则仅登记人工历史，不迁入。

退出码 2 表示停止或需要核对，3 表示输入、存储或运行异常。即使退出码为 0 也必须按 code 判断。共享本地 SQLite 的写锁只能避免共用该库的并发占位，不能保证网络端只处理一次。台账路径错误、多台设备、并发更新目标消息等风险需通过发送前核对与发送后查证控制。

## v0.2.1 收件验算

`reserve` 仅在 RESERVED 时增加 packet 字段。它包含交接线六个字段 project、topic、source、target、kind、parent，以及 id、rev、base、mode、hash、payload。按原样传递该对象，不附快照之外的操作元数据。普通来件 parent 为空串。收件人按顺序只用实际收到的包，不使用发件方候选资料反推结果。

在 Skill 根目录运行 `python3 -B scripts/handoff.py verify`，从标准输入传一个 JSON 对象。下列是两种输入构造方式，用 packet1、packet2、previous 表示已经解析的实际对象。不可把示例变量名当作来件字符串。

```python
first = {"packets": [packet1]}
from_start = {"packets": [packet1, packet2]}
from_prior = {"prior": previous["snapshot"], "packets": [packet2]}
```

只读命令不建库，不联网。成功返回 VERIFIED、最后一包 id、实算 computed、count 和带路由的 snapshot。接收人先对照预期端点、业务范围和原交接，自己核验原始来件，再在获准范围内保留 snapshot。不得取待验包里声称的旧摘要代替可信快照。默认不向对话披露全量历史。

- 首包须为无基准的 FULL。后续 DELTA 从已核实快照添加、替换或撤销。FULL 新版需覆盖变化并说明撤销。RESEND 必须同版同摘要。检查各包路由、基准版本与摘要、条目类型、操作合法性及重建摘要。
- NEED_BASE 缺少完整起点。INVALID_PRIOR 旧快照已变或格式不符。BASE_MISMATCH 或 WRONG_ROUTE 须复查来件链。INVALID_DELTA 表示新增覆盖已有键、修改不存在的键等。HASH_MISMATCH 报实算值。失败退出码 2，index 从 0 开始，失败不返回新快照。输入解析错误退出码 3。
- SHA-256 只覆盖 items。投递人身份、撤销理由、附件、正文语义、回执及用户授权都需另核。脚本不自动把验算写入 ACK。把“收到”和“实算通过”分栏登记。旧版没有结构化原包时不得仅据回显报告通过。

## 反馈中的本地状态

拟稿时区分 `{"local_status":"草稿，未发送","items":{"review":{"type":"proposal","text":"建议增补标注，尚未采纳。","evidence":"复核记录"}}}`。仅将 items 和必要撤销依据纳入业务差异。local_status 仅供本地阅读，不入摘要、授权绑定、台账或 packet，不能代替 intent、active 或用户授权。明确“先别发”时必须用 draft 或 hold。切换状态不能触发发送。

错误项返回字段路径。非法类型另给出六个可选值。反馈项夹带常见传输状态时，预览和验算会返回 LOCAL_STATUS_IN_BODY，要求分离字段。规则匹配可能误报，也无法枚举所有同义词，因此仍须人工检查附言和 packet。涉及真实业务的未发布事实要写清对象，如“展览公告尚未发布”。禁止用脚本自动删除整句或推定已获批准。
