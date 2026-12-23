// 演示数据：内容是编的，只有两款游戏的名字和画面是真的。字段严格按接口约定 v1，
// 带 ＊ 的是网页希望后台补的字段（见 ../DESIGN.md），没有它们网页也能退化显示。

export const TYPES = {
  ticket:     { label: '工单',     mark: '工', layout: 'track' },
  feature:    { label: '游戏功能', mark: '功', layout: 'track' },
  acceptance: { label: '成品验收', mark: '验', layout: 'media' },
  decision:   { label: '拍板',     mark: '拍', layout: 'choice' },
  research:   { label: '市场调研', mark: '研', layout: 'report' },
  release:    { label: '发版',     mark: '版', layout: 'track' },
  reminder:   { label: '提醒',     mark: '提', layout: 'line' },
  // 这一类前端代码里完全没有出现过：用来证明新增类型不用改前端
  contract:   { label: '合同',     mark: '合', layout: 'report' },
};

// Task 按机主的三个范围归类（可配置）；工作区和 bot 是另一件事：谁在负责
export const GROUPS = [
  { id: 'builda', title: 'Builda' },
  { id: 'company', title: '游戏公司' },
  { id: 'studio', title: '游戏工作室' },
  { id: 'xianjue', title: '仙诀', parent: 'studio' },
  { id: 'sanguo', title: '三国文明', parent: 'studio' },
];

export const WORKSPACES = [
  { id: 'builda', title: 'Builda', bots: [{ id: 'builda', name: 'Builda' }] },
  { id: 'company', title: '游戏公司', bots: [{ id: 'gm', name: '总经理' }, { id: 'market', name: '市场运营' }, { id: 'engine', name: '引擎' }] },
  { id: 'xianjue', title: '仙诀', bots: [{ id: 'xianjue', name: '仙诀' }] },
  { id: 'sanguo', title: '三国文明', bots: [{ id: 'sanguo', name: '三国文明' }] },
];
const MANAGER = { id: 'mashu', name: '麻薯' };
const BOT = Object.fromEntries(WORKSPACES.flatMap((w) => w.bots.map((b) => [b.id, { bot: b, workspace: { id: w.id, title: w.title } }])));
// 谁负责：多数按范围走，少数不是（首发时间归总经理，提审归市场运营，电脑本身的事归麻薯）
const OWNER = { 1198: 'gm', 1214: 'gm', 1169: 'market', 1175: 'mashu', 1187: 'engine', 1873: 'gm', 1875: 'gm', 1899: 'gm' };
const BY_GROUP = { builda: 'builda', company: 'market', xianjue: 'xianjue', sanguo: 'sanguo' };

const shot = (name, alt, w = 1280, h = 592) => ({ src: `./demo/shots/${name}.webp`, alt, w, h });
const TICKET = ['方案', '开发', '测试服', '验收', '上线'];
const FEATURE = ['方案', '美术', '实现', '联调', '验收'];
const steps = (names, done) => ({ done, total: names.length, steps: names });

// 每行：分钟前更新 + 卡片字段 + 详情字段
const NORMAL = [
  {
    num: 1207, type: 'acceptance', group: 'xianjue', status: 'needs_you', ago: 26, unseen: true,
    title: '《仙诀》开场剧情插画',
    headline: '五张都画完了，已经放进游戏里跑通',
    ask: { id: 'a1207', kind: 'accept', question: '这五张的画风和分镜，可以定稿吗？' },
    cover: shot('xj-dream', '天门崩塌，仙界只剩最后一位剑尊'), media_count: 5,
    done_means: '五张插画定稿，放进第一章开场，手机上文字不挡主体。',
    blocks: [
      { kind: 'gallery', title: '成品', items: [
        { ...shot('xj-dream', '天门崩塌'), caption: '第 1 幕　天门崩塌，仙界只剩最后一位剑尊' },
        { ...shot('xj-gate', '天门之战前夜'), caption: '第 2 幕　天门之战前夜' },
        { ...shot('xj-demon', '魔尊登场'), caption: '第 3 幕　魔尊：「说过了，会一直追。」' },
        { ...shot('xj-seal', '门缝里的镜光'), caption: '第 4 幕　门缝里，有一点镜光' },
        { ...shot('xj-lotus', '莲塘里的小师弟'), caption: '第 5 幕　莲塘边的小师弟，往事收尾' },
      ] },
      { kind: 'text', title: '这一版改了什么', text: '按你上次说的三点改：\n\n1. **整体压暗**，只留朱砂红和纸色，和主城画面接得上。\n2. **魔尊不露脸**，只给到肩膀，第三章再正式登场。\n3. **文字让开主体**\n   - 台词统一放在下方三分之一处\n   - 「跳过」按钮挪到右上角，不压画面\n\n> 第 5 幕的莲塘是新加的。没有它，从天门直接跳到青石渡会很突然。' },
      { kind: 'checklist', title: '完成标准', items: [
        { text: '五张插画按顺序放进第一章开场', done: true },
        { text: '390 宽的手机上，台词不挡人物', done: true },
        { text: '全部加载完不超过 2 秒（实测 1.3 秒）', done: true },
        { text: '你确认画风和分镜', done: false },
      ] },
      { kind: 'facts', title: '规格', items: [
        { label: '尺寸', value: '2560×1184，共 5 张' },
        { label: '总大小', value: '4.1 MB' },
        { label: '用在哪', value: '第一章开场、老玩家回顾' },
      ] },
      { kind: 'link', title: '试玩', href: 'https://example.com/xianjue/opening', text: '从第一章开场开始玩', note: '手机浏览器可以直接打开，大约 40 秒' },
    ],
    steps: [['重画五张插画', 'done', 0], ['接进第一章开场', 'done', 1], ['手机排版检查', 'done', 2], ['你验收', 'now']],
    workers: [
      { name: '插画定稿', state: 'done', note: '五张导出完成' },
      { name: '接进开场', state: 'done', note: '第一章跑通，录了一遍' },
      { name: '手机排版检查', state: 'done', note: '390 和 430 两种宽度都看过' },
    ],
    events: [
      { ago: 26, who: '麻薯', text: '交付五张插画，等你验收' },
      { ago: 64, who: '手机排版检查', text: '第 3 幕台词压到了魔尊的手，已经下移' },
      { ago: 190, who: '接进开场', text: '第一章开场跑通，加载 1.3 秒' },
      { ago: 1500, who: '你', text: '退回：太亮了，和主城不像一个游戏' },
      { ago: 1720, who: '麻薯', text: '交付第一版四张' },
    ],
  },
  {
    num: 1198, type: 'decision', group: 'xianjue', status: 'needs_you', ago: 48, unseen: true,
    title: '《仙诀》首发定在什么时候',
    headline: '版本周五下午能好，差你定时间',
    ask: { id: 'a1198', kind: 'choose', question: '周五晚上、周六上午，还是元旦后？', recommended: 'fri',
      why: '周五晚上在线的人最多，真出问题也还有整个周末能修。',
      options: [
        { id: 'fri', label: '周五 20:00', note: '人最多。客服和值班已经排好' },
        { id: 'sat', label: '周六 10:00', note: '多一晚测试，少一个高峰' },
        { id: 'jan', label: '元旦后 1 月 4 日', note: '最稳，但会撞上两款同类新游' },
      ] },
    done_means: '定下日期后，由总经理通知市场、客服和仙诀按这个时间排。',
    blocks: [
      { kind: 'table', title: '三个时间怎么比', columns: ['时间', '预计首日新增', '测试余量', '风险'], rows: [
        ['周五 20:00', '约 3,200', '6 小时', '晚上出问题要当场修'],
        ['周六 10:00', '约 2,400', '20 小时', '错过周五晚高峰'],
        ['1 月 4 日', '约 1,900', '10 天', '同周有两款修仙新游'],
      ] },
      { kind: 'diagram', title: '定下来以后怎么走', source: 'flowchart LR\n  A[你定时间] --> B[总经理通知]\n  B --> C[市场排预热]\n  B --> D[客服排班]\n  B --> E[仙诀打正式包]\n  E --> F{真机走查}\n  F -->|通过| G[上架]\n  F -->|不通过| E' },
    ],
    workers: [], events: [{ ago: 48, who: '麻薯', text: '市场、客服和打包都问过了，只差定时间' }],
  },
  {
    num: 1842, type: 'ticket', group: 'builda', status: 'needs_you', ago: 95,
    title: '云存档在弱网下会丢最后一步',
    headline: '测试服修好了，等你同意上线',
    progress: steps(TICKET, 3),
    ask: { id: 'a1842', kind: 'choose', question: '现在上线，还是等周五的游戏先发完？', recommended: 'now',
      why: '改动只有存档这一处，能单独退回。先上，《仙诀》首发就不会丢档。',
      options: [
        { id: 'now', label: '今天就上线', note: '约 10 分钟，不停服' },
        { id: 'later', label: '等周五发完再上', note: '首发那晚仍可能丢最后一步' },
      ] },
    done_means: '断网、切后台、直接杀进程，三种情况都不丢最后一步。',
    blocks: [
      { kind: 'text', title: '原因和改法', text: '断网时，**最后一次存档只留在内存里**，切到后台就没了。\n\n现在先写进本地，联网后再补传；本地和云端对不上时，用时间更新的那份，旧的留 7 天备查。' },
      { kind: 'checklist', title: '完成标准', items: [
        { text: '断网 30 秒后恢复，进度不丢', done: true },
        { text: '切后台再杀进程，进度不丢', done: true },
        { text: '两台设备同时玩，以更新的为准', done: true },
        { text: '正式服观察 24 小时，丢档报告为 0', done: false },
      ] },
      { kind: 'table', title: '测试服结果', columns: ['场景', '次数', '丢档'], rows: [['断网 30 秒', '200', '0'], ['切后台杀进程', '200', '0'], ['两台设备同时玩', '50', '0']] },
    ],
    workers: [{ name: '存档修复', state: 'done', note: '代码已合到测试分支' }, { name: '弱网回归', state: 'done', note: '450 次全部通过' }],
    events: [
      { ago: 95, who: '麻薯', text: '测试服通过，等你同意上线' },
      { ago: 210, who: '弱网回归', text: '450 次测试，丢档 0 次' },
      { ago: 520, who: '存档修复', text: '找到原因：最后一次写入只在内存里' },
    ],
  },
  {
    num: 1175, type: 'reminder', group: 'company', status: 'needs_you', ago: 140,
    title: '电脑磁盘只剩 15.8 GB',
    headline: '能清出 38 GB，都是能重新生成的东西',
    ask: { id: 'a1175', kind: 'choose', question: '清哪些？', recommended: 'all', merged: 3,
      why: '旧构建和缓存都能重新生成，清完不影响周五的包。',
      options: [
        { id: 'all', label: '缓存和旧构建都清', note: '清出 38 GB' },
        { id: 'cache', label: '只清缓存', note: '清出 21 GB' },
        { id: 'keep', label: '先不清', note: '低于 10 GB 再来问你' },
      ] },
    done_means: '低于 20 GB 就提醒你；清完回到 40 GB 以上，周五的包不受影响。',
    blocks: [
      { kind: 'facts', title: '占地方的是这些', items: [
        { label: '旧的游戏构建', value: '17.2 GB，都超过 14 天' },
        { label: '依赖和浏览器缓存', value: '21.1 GB' },
        { label: '不会动', value: '源码、素材、存档、聊天记录' },
      ] },
    ],
    workers: [], events: [{ ago: 140, who: '麻薯', text: '同类提醒合并成一条（磁盘、构建缓存、日志）' }],
  },
  {
    num: 1214, type: 'release', group: 'xianjue', status: 'working', ago: 12, unseen: true,
    title: '《仙诀》首发清单',
    headline: '18 项做完 14 项，还差真机走查和商店图',
    progress: { done: 14, total: 18, label: '真机走查' },
    done_means: '18 项全部打勾，正式包能装、能玩、能付款。',
    blocks: [{ kind: 'checklist', title: '还没完成的 4 项', items: [
      { text: '安卓真机走查（3 台）', done: false }, { text: '商店截图换成新主城', done: false },
      { text: '正式包签名', done: false }, { text: '你定首发时间', done: false } ] }],
    workers: [{ name: '真机走查', state: 'working', note: '第 2 台，跑到第一章末尾' }], events: [{ ago: 12, who: '麻薯', text: '客服话术已经备好' }],
  },
  {
    num: 1203, type: 'feature', group: 'xianjue', status: 'working', ago: 34,
    title: '《仙诀》主城栖云坊',
    headline: '十座建筑摆好了，在调人物被屋檐挡住的问题',
    progress: steps(FEATURE, 2), cover: shot('xj-town', '栖云坊主城，中间是藏经楼'), media_count: 4,
    done_means: '主城能逛、能进店，手机上稳定 50 帧以上。',
    blocks: [{ kind: 'gallery', title: '现在的样子', items: [
      { ...shot('xj-town', '栖云坊主城'), caption: '主城全景' }, { ...shot('xj-town2', '栖云坊街口'), caption: '街口，灯笼会随时间亮起' },
      { ...shot('xj-town3', '主线石碑'), caption: '主线石碑前' }, { ...shot('xj-build', '十座建筑', 1280, 411), caption: '十座建筑的单体图' }] }],
    workers: [{ name: '遮挡处理', state: 'working', note: '在改屋檐的前后层' }, { name: '灯笼光照', state: 'working', note: '入夜后逐盏点亮' }], events: [{ ago: 34, who: '麻薯', text: '十座建筑全部摆好' }],
  },
  {
    num: 1188, type: 'feature', group: 'sanguo', status: 'working', ago: 71,
    title: '《三国文明》襄阳城经营',
    headline: '农田、伐木场、兵营都能升级了，在配数值',
    progress: steps(FEATURE, 3), cover: shot('sg-city', '襄阳城内的农田、兵营和城主府', 390, 844), media_count: 2,
    done_means: '玩满 20 回合不缺粮也不爆仓。',
    blocks: [{ kind: 'gallery', title: '现在的样子', items: [
      { ...shot('sg-city', '襄阳城', 390, 844), caption: '襄阳城，兵营升到 2 级' }, { ...shot('sg-income', '每回合收支', 390, 912), caption: '每回合收支，一眼看出缺什么' }] }],
    workers: [{ name: '数值配置', state: 'working', note: '跑 20 回合模拟' }], events: [{ ago: 71, who: '麻薯', text: '三种建筑都能升到 3 级' }],
  },
  {
    num: 1160, type: 'research', group: 'company', status: 'working', ago: 180,
    title: '近 90 天修仙新游怎么起量',
    headline: '12 款里 7 款靠短剧买量，留得住人的只有 2 款',
    done_means: '说清楚谁起量了、为什么，以及《仙诀》能学哪一条。',
    blocks: [
      { kind: 'text', title: '先说结论', text: '**短剧能把人带来，留不住人。** 留存最好的两款都没买短剧量，靠的是开局 3 分钟内就给一次「打赢」的爽感。\n\n### 《仙诀》能学的\n\n- 把第一场打赢提前到 **90 秒内**，现在是 2 分 40 秒\n- 商店首图用打斗画面，不用立绘\n  - 用打斗图的 5 款，点击率平均高四成\n  - 立绘图适合放到第三张以后\n- 短剧先不投，等次日留存过 35% 再说' },
      { kind: 'table', title: '留存最好的和最差的', columns: ['游戏', '起量方式', '次日留存', '7 日留存'], rows: [['新游 A', '口碑、主播试玩', '41%', '17%'], ['新游 B', '商店推荐', '38%', '15%'], ['新游 C', '短剧买量', '22%', '4%'], ['新游 D', '短剧买量', '19%', '3%']] },
      { kind: 'diagram', title: '12 款怎么分', source: 'mindmap\n  root((修仙新游))\n    短剧买量 7 款\n      前三天冲得高\n      七日留存 5% 以下\n    商店推荐 3 款\n      靠首图和评分\n    口碑 2 款\n      开局 3 分钟内打赢\n      主播愿意播' },
    ],
    workers: [{ name: '留存数据核对', state: 'working', note: '还差 2 款' }], events: [{ ago: 180, who: '麻薯', text: '补完 10 款的留存数据' }],
  },
  {
    num: 1191, type: 'feature', group: 'sanguo', status: 'working', ago: 205,
    title: '《三国文明》出征和攻城',
    headline: '九座城都能打了，在教曹操主动进攻',
    progress: steps(FEATURE, 2), cover: shot('sg-world', '天下地图，洛阳被选中', 1280, 800), media_count: 3,
    done_means: '电脑对手会主动出兵，20 回合内能分出胜负。',
    blocks: [{ kind: 'gallery', title: '现在的样子', items: [
      { ...shot('sg-world', '天下地图', 1280, 800), caption: '天下地图' }, { ...shot('sg-war', '洛阳攻防', 1280, 800), caption: '洛阳攻防' }, { ...shot('sg-march', '选将出征', 390, 844), caption: '手机上选将出征' }] }],
    workers: [{ name: '电脑对手', state: 'working', note: '曹操会先打最弱的邻城' }], events: [{ ago: 205, who: '麻薯', text: '九座城的攻防都跑通了' }],
  },
  {
    num: 1187, type: 'feature', group: 'company', status: 'working', ago: 160,
    title: '引擎在低端手机上发烫',
    headline: '一帧里重复算了三次阴影，改掉后降了 6 度', progress: steps(FEATURE, 2),
    done_means: '玩 20 分钟，机身不超过 42 度，帧率不低于 50。', blocks: [], workers: [{ name: '阴影合并', state: 'working', note: '在两台旧手机上对比' }], events: [{ ago: 160, who: '麻薯', text: '找到发烫的原因' }],
  },
  {
    num: 1169, type: 'release', group: 'xianjue', status: 'waiting', ago: 320,
    title: '应用商店提审',
    headline: '资料交齐了，审核一般要 1～2 个工作日', progress: { done: 3, total: 4, label: '等审核' },
    done_means: '审核通过，可以随时上架。', blocks: [], workers: [], events: [],
  },
  {
    num: 1220, type: 'research', group: 'company', status: 'planned', ago: 1500,
    title: '赛季制策略游戏怎么做续玩', headline: '等《三国文明》数值定了再开始',
    done_means: '', blocks: [], workers: [], events: [],
  },
  {
    num: 1218, type: 'feature', group: 'sanguo', status: 'planned', ago: 1700,
    title: '《三国文明》武将列传', headline: '排在出征之后', progress: steps(FEATURE, 0),
    done_means: '', blocks: [], workers: [], events: [],
  },
  {
    num: 1201, type: 'acceptance', group: 'xianjue', status: 'done', ago: 25,
    title: '《仙诀》战斗界面第二版', headline: '你验收通过，已经进首发包',
    cover: shot('xj-stage', '战斗界面'), media_count: 3,
    done_means: '', blocks: [{ kind: 'gallery', title: '成品', items: [{ ...shot('xj-stage', '战斗界面'), caption: '闯关' }, { ...shot('xj-fight', '连击'), caption: '连击和击杀' }, { ...shot('xj-result', '结算'), caption: '通关结算' }] }], workers: [], events: [],
  },
  {
    num: 1830, type: 'ticket', group: 'builda', status: 'done', ago: 55,
    title: '登录验证码偶尔收不到', headline: '换了备用通道，三天没有再出现', progress: steps(TICKET, 5),
    done_means: '', blocks: [], workers: [], events: [],
  },
];

// 压力数据：[编号, 类型, 范围, 状态, 标题, 一句现在怎么样, 其他]
const T = (n) => ({ progress: steps(TICKET, n) });
const F = (n) => ({ progress: steps(FEATURE, n) });
const accept = (q) => ({ ask: { kind: 'accept', question: q } });
const pick = (question, recommended, why, ...options) => ({ ask: { kind: 'choose', question, recommended, why, options: options.map(([id, label, note]) => ({ id, label, note })) } });
const STRESS = [
  [1872, 'ticket', 'builda', 'needs_you', '三张工单都在等你同意上线', '都在测试服通过了，可以一起上', { ...T(3), ...pick('三张一起上，还是分开？', 'together', '互不影响，一起上只停一次。', ['together', '一起上线', '今晚 23:00'], ['split', '分三次上', '每天一张']) }],
  [1873, 'contract', 'company', 'needs_you', '配音外包合同', '对方加了一条：样音也算交付，要另付 20%', pick('这一条接不接受？', 'no', '上次合作样音没有单独收费。', ['no', '不接受，按老合同', '他们大概率会同意'], ['half', '样音付 10%', '折中'], ['yes', '接受', '多花约 3,600 元'])],
  [1886, 'ticket', 'builda', 'working', '素材库搜索搜不到中文标签，英文标签正常，带空格的标签也搜不到', '分词没配好，换完要重建一次索引，预计今晚跑完，不影响白天使用，明早给结果', { ...T(1), workers: 3 }],
  [1881, 'ticket', 'builda', 'working', '在线房间偶尔进不去', '复现出来了：同名房间会撞', { ...T(1), workers: 2 }],
  [1904, 'feature', 'xianjue', 'planned', '《仙诀》宗门战', '等首发后看人数再决定', F(0)],
  [1905, 'feature', 'sanguo', 'planned', '《三国文明》联盟', '排在出征之后', F(0)],
  [1907, 'research', 'company', 'planned', '海外商店上架要求', '元旦后开始', {}],
];

// 历史记录：批量编出来的，用来看 200 件以上时还好不好找
const PAST = {
  ticket: ['builda', ['头像上传', '评论区', '草稿保存', '作品封面', '私信提醒', '搜索结果', '登录页', '作者主页', '收藏夹', '举报入口', '素材库', '发布按钮', '历史版本', '消息红点', '支付页', '关注列表', '标签页', '试玩链接', '数据面板', '协作邀请', '版本对比', '反馈表单'], ['偶尔失败', '在手机上错位', '打开很慢', '深色模式看不清', '断网后没提示'], '已上线，三天没有再出现'],
  feature: ['xianjue', ['《仙诀》芦苇滩', '《仙诀》青石渡', '《仙诀》剑意连击', '《仙诀》心法图鉴', '《仙诀》灵石掉落', '《三国文明》农田', '《三国文明》军报', '《三国文明》武将任命', '《三国文明》存档', '《仙诀》小地图', '《仙诀》掉落提示', '《三国文明》音效'], ['第一版', '手感调整', '手机适配', '数值平衡'], '做完并合入主线'],
  acceptance: ['xianjue', ['《仙诀》角色立绘', '《仙诀》技能图标', '《仙诀》商店首图', '《三国文明》城池图标', '《三国文明》开场画面', '《仙诀》宣传图', '《三国文明》武将头像', '《仙诀》结算页'], ['第一版', '第二版', '定稿'], '你验收通过了'],
  research: ['company', ['小游戏买量', '修仙题材', '策略游戏', '主播合作', '海外渠道'], ['的价格', '的留存', '的头部产品'], '结论已经写进方案'],
  reminder: ['company', ['域名续费', '证书到期', '税表提交', '服务器续费', '备案更新'], ['（7 月）', '（9 月）', '（11 月）'], '按时办完了'],
};
function past(count) {
  const all = Object.entries(PAST).flatMap(([type, [group, a, b, line]]) => a.flatMap((x) => b.map((y) => ({ type, group: x.includes('三国') ? 'sanguo' : group, title: x + y, headline: line }))));
  const mix = (t) => [...t].reduce((n, c) => (n * 33 + c.codePointAt(0)) % 99991, 7);      // 固定的乱序，每次打开都一样
  return all.sort((m, n) => mix(m.title) - mix(n.title)).slice(0, count).map((it, i) => ({ ...it, num: 1150 - i, status: i % 23 === 22 ? 'canceled' : 'done', ago: 1500 + i * 610 }));
}

// bot 不能往列表里加，只能提议；麻薯合并成一条来问
const PROPOSALS = [
  { id: 'p1', title: '《仙诀》把第一场打赢提前到 90 秒内', why: '留存最好的两款新游都这么做', from: '市场运营' },
  { id: 'p2', title: '工单列表按版本筛选', why: '这周有 4 个人问过', from: 'Builda' },
];

const ROLE = { ticket: '修复', feature: '实现', research: '查资料', release: '回归测试', contract: '核对条款' };

// 步骤是 Task 里面的东西，不另成 Task。没写步骤的，用流程名补上，在做的 worker 挂在当前这一步
function plan(raw, workers) {
  const at = (w) => ({ id: w.id, name: w.name, state: w.state, note: w.note });
  if (raw.steps) return raw.steps.map(([title, state, i]) => ({ title, state, workers: i === undefined ? [] : [at(workers[i])] }));
  const p = raw.progress;
  if (p?.steps && raw.status !== 'done') return p.steps.map((title, i) => { const state = i < p.done ? 'done' : i === p.done ? 'now' : 'todo'; return { title, state, workers: state === 'now' ? workers.filter((w) => w.state === 'working').map(at) : i === p.done - 1 ? workers.filter((w) => w.state !== 'working').map(at) : [] }; });
  return workers.map((w) => ({ title: w.name, state: w.state === 'working' ? 'now' : 'done', workers: [at(w)] }));
}

function finish(raw, now) {
  const t = TYPES[raw.type]; const owner = OWNER[raw.num] || BY_GROUP[raw.group]; const own = BOT[owner] || { bot: MANAGER };
  const ts = (ago) => new Date(now - ago * 60000).toISOString();
  const n = typeof raw.workers === 'number' ? raw.workers : 0;
  const workers = (n ? Array.from({ length: n }, (_, i) => ({ name: `${ROLE[raw.type] || '处理'}${n > 1 ? ` ${i + 1}` : ''}`, state: 'working', note: raw.headline })) : raw.workers || [])
    .map((w, i) => ({ id: `w_${raw.num}_${i}`, started_at: ts(raw.ago + 45 + i * 30), ...w }));
  return {
    id: `it_${raw.num}`, num: raw.num, title: raw.title, type: raw.type, type_label: t.label, mark: t.mark, layout: t.layout,
    group: raw.group, status: raw.status, headline: raw.headline,
    ask: raw.status === 'needs_you' && raw.ask ? { id: `ask_${raw.num}`, ...raw.ask } : undefined,
    bot: own.bot, workspace: own.workspace, progress: raw.progress, cover: raw.cover, media_count: raw.media_count,
    updated_at: ts(raw.ago), unseen: !!raw.unseen, version: 1,
    done_means: raw.done_means || '', fields: {}, blocks: raw.blocks || [], assets: [],
    workers, workers_running: workers.filter((w) => w.state === 'working').length, steps: plan(raw, workers), order: raw.order ?? 1e6,
    events: (raw.events || []).map((e, i) => ({ id: `e_${raw.num}_${i}`, at: ts(e.ago), who: e.who === '麻薯' ? own.bot.name : e.who, text: e.text })),
  };
}

const BRIEF = {
  normal: '今天先定《仙诀》的首发时间，别的都不急。',
  empty: '今天没有要你定的事。《仙诀》真机走查下午出结果。',
  stress: '等你的事有点多，先看《仙诀》这两件，其余晚上再看也行。',
};

function chat(mode, now) {
  const at = (ago) => new Date(now - ago * 60000).toISOString();
  const list = [
    [2905, 'me', '登录验证码那个问题还有人报吗？'],
    [2904, 'bot', '没有了。换到备用通道以后，三天里 0 条新报告，#1830 已经结掉。'],
    [1560, 'me', '仙诀的开场插画太亮了，和主城不像一个游戏'],
    [1559, 'bot', '已经退回给仙诀重画，要求是：**整体压暗，只留朱砂红和纸色**。大约今天早上给你新的一版。'],
    [1510, 'me', '市场那边帮我查一下最近修仙新游都是怎么起量的，别给我一大堆链接'],
    [1509, 'bot', '好，已经交给市场运营。只给你三样：结论、一张对比表、《仙诀》能学哪一条。'],
  ];
  const brief = {
    normal: `**今天的安排**\n\n等你的有 4 件，两件最好上午看：\n\n1. 首发时间（#1198）。版本周五下午能好，我建议**周五 20:00**。\n2. 开场插画（#1207）。按你上次说的压暗了，五张都放进游戏里了。\n\n另外两件不急：云存档上线、清磁盘。bot 提议加两件新 Task，我合成了一条，放在列表里等你看。`,
    empty: '**今天的安排**\n\n没有要你定的事，都在往前走：\n\n- 《仙诀》首发清单做完 14 项，真机走查下午出结果\n- 《三国文明》在配襄阳城的数值\n\n有要你看的我再叫你。',
    stress: '**今天的安排**\n\n列表里 15 件，等你的有 6 件，不用一次看完：\n\n1. 开场插画（#1207）和首发时间（#1198），影响周五，先看这两件。\n2. 三张工单合成了一条（#1872），点一次就行。\n3. 其余 3 件都不影响周五，晚上看也来得及。',
  }[mode];
  list.push([50, 'bot', brief, { steps: 6, secs: 72, label: '看了 6 个 bot 的汇报' }]);
  if (mode !== 'empty') list.push([44, 'me', '周五那晚谁值班？'], [43, 'bot', '客服小组排了 18:00 到凌晨 1:00，服务器由 Builda 盯着。要是改到周六，我再重新排。']);
  return list.map(([ago, who, text, activity], i) => ({ id: 1000 + i, who, text, at: at(ago), activity }));
}

// 更早的聊天：按页现编，证明能一直往前翻
export function olderChat(before, now, count = 20) {
  const qa = [
    ['三国文明现在能玩到哪了？', '能玩到第 12 回合。再往后电脑对手还不会主动打你，这周补上。'],
    ['昨天的工单都清了吗', '清了 5 张，剩 2 张在等外部。不用你管。'],
    ['把提醒改少一点', '好。以后同一类的合并成一条，没有变化就不发。'],
    ['仙诀的主城谁在做', '仙诀派了两个 worker：一个摆建筑，一个调光照。'],
    ['下周我有两天不在', '记下了。这两天只留必须你定的，其余我先处理，回来给你一页汇总。'],
  ];
  const out = [];
  for (let id = before - 1; id >= Math.max(1, before - count); id--) {
    const k = Math.floor(id / 2) % qa.length;
    out.unshift({ id, who: id % 2 ? 'bot' : 'me', text: qa[k][id % 2], at: new Date(now - (3000 + (1000 - id) * 210) * 60000).toISOString() });
  }
  return out;
}

// 「没有事等你」时，这四件换成已经往前走的样子
const EMPTY = {
  1207: { status: 'done', headline: '你昨晚验收通过，已经进首发包' },
  1198: { status: 'done', headline: '定在周五 20:00，市场、客服和打包都排好了' },
  1842: { status: 'working', headline: '已经上线，观察 24 小时，目前没有丢档', progress: steps(TICKET, 4) },
  1175: { status: 'done', headline: '清出 38 GB，还剩 53.6 GB' },
};

export function build(mode, now = Date.now()) {
  let raws = NORMAL.map((r) => ({ ...r }));
  if (mode === 'empty') raws = raws.map((r) => (EMPTY[r.num] ? { ...r, ...EMPTY[r.num], ask: undefined } : r));
  if (mode === 'stress') raws = raws.concat(STRESS.map(([num, type, group, status, title, headline, more], i) => ({ num, type, group, status, title, headline, ago: 150 + i * 37, ...more })));
  raws = raws.map((r, i) => ({ ...r, order: i })).concat(past(mode === 'stress' ? 205 : 42));
  return {
    mode, now,
    manager: { id: 'mashu', name: '麻薯', state: 'idle', brief: { text: BRIEF[mode], at: new Date(now - 50 * 60000).toISOString() } },
    workspaces: WORKSPACES,
    groups: GROUPS,
    items: raws.map((r) => finish(r, now)), proposals: mode === 'empty' ? [] : PROPOSALS.map((p) => ({ ...p })),
    chat: chat(mode, now),
  };
}

// worker 的对话：它向自己的 bot 汇报，机主只看；想改什么跟 bot 或麻薯说
export function workerChat(it, w) {
  const t0 = new Date(w.started_at).getTime(); const at = (min) => new Date(t0 + min * 60000).toISOString();
  const list = [
    { who: 'lead', text: `**${it.title}**\n\n${it.done_means ? `怎样算做完：${it.done_means}\n\n` : ''}只做这一件，做完把结果交给我。`, at: at(0) },
    { who: 'worker', text: `收到。我负责「${w.name}」，先看现在的样子，再动手。`, at: at(1), activity: { label: '看了 5 个文件', secs: 48 } },
    { who: 'worker', text: w.note, at: at(24), activity: { label: '改了 3 个文件，跑了 2 次检查', secs: 832 } },
  ];
  if (w.state === 'done') list.push({ who: 'worker', text: '做完了，结果和截图已经放到 Task 上。', at: at(38) }, { who: 'lead', text: '核对过了，没有问题，到这里结束。', at: at(41) });
  return list.map((m, i) => ({ id: i + 1, ...m }));
}
// bot 的对话：麻薯把事交下来，bot 派 worker、回结果；机主也能直接在这里说
export function botChat(bot, items, now) {
  const at = (ago) => new Date(now - ago * 60000).toISOString(); const out = [];
  items.slice(0, 3).reverse().forEach((it, i) => {
    const base = 60 * (4 - i) + 20;
    out.push({ who: 'lead', text: `#${it.num} ${it.title}\n\n${it.done_means ? `怎样算做完：${it.done_means}` : '做完把结果交给我。'}`, at: at(base) });
    const names = it.workers.map((w) => `「${w.name}」`).join('、');
    out.push({ who: 'bot', text: `${names ? `派了 ${it.workers.length} 个 worker：${names}。\n\n` : ''}${it.headline}。`, at: at(base - 22), activity: { label: '核对了 worker 的结果', secs: 41 } });
  });
  return out.map((m, i) => ({ id: 100 + i, ...m }));
}
