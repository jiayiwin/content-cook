// vision-review：看帧自检（components/VisionCheckCard.vue、VisionBadge.vue）、任务中心的种类名、问题卡分类「看帧」。
// key 是中文原文（含占位符）。「首帧」「视频」沿用别的分片的翻译，这里不重复。
export default {
  '看帧自检': 'Frame self-check',
  '看帧': 'Frame check',
  // ---- 卡上的固定话
  '开始自检': 'Run self-check',
  '重新检': 'Check again',
  '自检中…': 'Checking...',
  '自检中…已经 {s} 秒（可以切走）': 'Checking... {s} s so far (you can leave this page)',
  '自检中…已检 {done}/{total} 镜（可以切走）': 'Checking... {done}/{total} shots done (you can leave this page)',
  '看帧自检失败：': 'Frame self-check failed:',
  '看帧自检完成': 'Frame self-check finished',
  '图重出过或声明改过，自检结果过时': 'The picture was regenerated or the declarations changed, so the self-check is out of date',
  '还没检过': 'Not checked yet',
  '让能看图的文本模型按程序出的核对单看每一镜：出场人数、声明的可读文字、有没有不该出现的字、先不揭示的东西露没露、景别视角是不是反了。模型只说看到了什么，对不对由程序和你的声明比。':
    'A text model that can read images looks at each shot against a checklist built by the program: how many characters are on screen, the readable text you declared, stray lettering, whether anything you are withholding shows, and whether the framing or angle came out reversed. The model only reports what it sees; the program compares that with your declarations.',
  '看帧自检（{what}）：{note}。\n\n模型按核对单逐条看图作答，程序再拿答案和你的声明比对。结果只摆出来给你看——不记重拍，不改任何审片裁决。':
    'Frame self-check ({what}): {note}.\n\nThe model answers the checklist item by item from the picture, then the program compares the answers with your declarations. The result is only shown to you — no retake is recorded and no review decision is changed.',
  '这是模型看图的判断，会看错；「看不出」不算问题。重拍与否由你在审片里决定。':
    'This is a model reading the picture, and it can be wrong; "cannot tell" is not a problem. Whether to retake is your call in review.',
  // ---- 按钮
  '检这一镜': 'Check this shot',
  '重新检这一镜': 'Check this shot again',
  '检没检过的（{n} 镜）': 'Check unchecked ({n} shots)',
  '全部重检（{n} 镜）': 'Recheck all ({n} shots)',
  // ---- 结果
  '对上了': 'Matches',
  '不符': 'Mismatch',
  '看不出': 'Cannot tell',
  '这一镜还没检过': 'This shot has not been checked yet',
  '这一镜没有能在图上核对的声明': 'This shot declares nothing that can be checked against the picture',
  '上次的结果对不上现在的图或声明，不再显示': 'The last result no longer matches the current picture or declarations, so it is hidden',
  '上次没检成：': 'The last check did not complete: ',
  '没检成：': 'Did not complete: ',
  '看的是视频里这几帧：': 'Frames sampled from the video: ',
  '模型看到：': 'The model saw: ',
  '依据：': 'Basis: ',
  '模型漏答 {missing} 条，另有 {dropped} 条回答不合格被丢掉': 'The model skipped {missing} items, and {dropped} malformed answers were dropped',
  '检过 {checked} 镜，{fails} 处不符': '{checked} shots checked, {fails} mismatches',
  '{n} 镜没检成': '{n} shots did not complete',
  '{n} 镜的结果过时': '{n} shots out of date',
  '检过的镜里没发现和声明不符的地方': 'Nothing in the checked shots contradicts the declarations',
  // ---- 镜头列表的角标
  '{what}自检 {n} 处不符': '{what} self-check: {n} mismatches',
  '{what}自检 ✓': '{what} self-check ✓',
  '{what}自检过时': '{what} self-check out of date',
  '{what}自检没检成': '{what} self-check did not complete',
  '看帧自检是模型按核对单看图的判断，不是审片裁决': 'The frame self-check is a model reading the picture against a checklist, not a review decision',
}
