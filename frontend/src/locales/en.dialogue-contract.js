// dialogue-contract：台词行的镜内开口秒（Shots.vue）、开始制作前的台词时长硬门与生成确认框里的点名（ModalHost.vue）。
// key 是中文原文（含 {n} 占位符）。
export default {
  // ---- Shots.vue：台词行
  '开口秒': 'Start (s)',
  '这句在本镜第几秒开口；留空 = 不指定': 'The second within this shot at which the line starts; leave empty = not specified',
  '开口秒（可选）：这句在本镜第几秒开口，写了会进视频提示词，模型不一定守；留空 = 不指定。':
    'Start second (optional): when this line starts inside the shot. It goes into the video prompt, but the model may not follow it; leave empty = not specified.',
  '开口秒要在 0 和本镜时长（{dur} 秒）之间': 'The start second must be between 0 and the duration of this shot ({dur} s)',
  '开口秒要按台词顺序从早到晚': 'Start seconds must go from early to late, in line order',
  // ---- ModalHost.vue：开始制作前的检查 / 生成确认框
  '这 {n} 镜的台词按正常语速、不留开口等待和反应也说不完，生成出来会被截——钱花了才看得见。建议先拆镜、删词或加时长；也可以强制开始。':
    'The lines in these {n} shot(s) cannot be finished at a normal pace even with no lead-in and no reaction time, so the generated lines would be cut off — and you would only see it after paying. Split the shot, cut words or add duration first; you can also force start.',
  '⚠ 这 {n} 镜的台词确定装不下本镜时长，生成出来会被截：': '⚠ The lines in these {n} shot(s) definitely do not fit their duration and would be cut off:',
  '台词会被截，仍然生成': 'Lines will be cut off — generate anyway',
}
