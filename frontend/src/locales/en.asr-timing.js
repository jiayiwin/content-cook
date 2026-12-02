// asr-timing：台词识别的时间与建议（Shots.vue 的识别结果区、Post.vue 的识别完成提示）、问题卡分类「剪辑」。
// key 是中文原文（含 {n} 占位符）。通用词（采用、重拍、自动）沿用别的分片。
export default {
  '剪辑': 'Edit',
  // ---- Shots.vue：识别结果下面的时间、建议与两个动作
  '原声可用': 'Original audio is usable',
  '先听一遍': 'Listen first',
  '这镜改走配音': 'Dub this shot',
  '视频重出过，上面这份识别结果对的是旧视频——重跑一次台词识别（不花钱）': 'The video was regenerated, so the result above belongs to the old video — run the dialogue ASR again (free)',
  '开口 {a}s · 收口 {b}s': 'Speech starts {a}s · ends {b}s',
  ' · 逐句 {s}': ' · per line {s}',
  ' · 片中入点 {cin}、用 {use}': ' · in the cut: starts at {cin}, uses {use}',
  '到镜尾': 'to the end',
  '建议：': 'Suggestion: ',
  '台词在 {a}–{b} 秒，片中只用了 {c}–{d} 秒，会截掉台词。建议入点 {cin} 秒、片中时长 {use} 秒（出点 {out} 秒）。': 'The line is spoken at {a}–{b}s but the cut only uses {c}–{d}s, so it gets cut off. Suggested: in point {cin}s, length in the cut {use}s (out point {out}s).',
  '采用建议入出点': 'Use suggested in/out points',
  '把 {id} 的入点改成 {cin} 秒、片中时长改成 {use} 秒（片中用源片的 {cin}–{out} 秒）？\n\n只改剪辑，不重新生成，不花钱。': 'Set the in point of {id} to {cin}s and its length in the cut to {use}s (the cut uses {cin}–{out}s of the source clip)?\n\nThis only changes the edit: nothing is regenerated and it costs nothing.',
  '项目已开始制作：会保存为一个新版本，已有的首帧、视频和识别结果直接带过去。': 'Production has started: this is saved as a new version, and the existing first frames, videos and ASR results are carried over.',
  '已采用建议入出点，重新装配 / 后期合成后生效': 'Suggested in/out points applied; they take effect the next time you assemble or composite',
  '把 {id} 加进「台词配音」的配音镜？\n\n后期合成时这一镜的台词改用角色绑定的 TTS 音色念，原声压低。这一步只改后期设置：不重新生成视频，不发请求。': 'Add {id} to the dubbed shots under Dialogue dubbing?\n\nWhen compositing, this shot\'s lines are spoken with the TTS voice bound to the character and the original audio is ducked. This step only changes post settings: no video is regenerated and no request is sent.',
  '还要先去角色页给{who}绑一个 TTS 音色，不绑的话后期合成会被拦下。': 'You also need to bind a TTS voice to {who} on the Characters page first, otherwise compositing will be blocked.',
  '改走配音': 'Dub it',
  '全集已经在走配音': 'The whole episode is already dubbed',
  '已把 {id} 加进配音镜，重新做一次后期合成后生效': '{id} added to the dubbed shots; it takes effect after you composite again',
  // ---- Post.vue：识别完成提示里的建议
  '建议改走配音：{shots}': 'Suggested for dubbing: {shots}',
  '建议重拍：{shots}': 'Suggested for retake: {shots}',
  '入出点会截掉台词：{shots}（镜头页可以一键采用建议值）': 'In/out points cut off the line: {shots} (the shot page can apply the suggested values in one click)',
}
