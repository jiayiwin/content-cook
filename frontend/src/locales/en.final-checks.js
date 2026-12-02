// final-checks：成片自动验收（components/FinalChecksCard.vue）、任务中心的种类名、问题卡的分类名。
// key 是中文原文（含 {n} 占位符）。逐项的检查名 / 结论 / 原因 / 改法由后端给，英文在 src/webui/i18n_rules.py。
export default {
  '成片自动验收': 'Final check',
  '成片验收': 'Final check',
  '自动验收': 'Automatic check',
  '开始验收': 'Run the check',
  '重新验收': 'Run again',
  '还没验收': 'Not checked yet',
  '结果过时': 'Out of date',
  '全部通过': 'All passed',
  '有提醒': 'Reminders',
  '有不通过的项': 'Failed checks',
  '没跑全': 'Incomplete',
  '提醒': 'Reminder',
  '不通过': 'Failed',
  '没跑': 'Not run',
  '验收完成': 'Check finished',
  '验收没跑成：': 'The check could not run: ',
  '结果过时了——重新验收一次': 'The result is out of date — run the check again',
  '没跑的项不算通过': 'checks that did not run do not count as passed',
  '没有找到 ffmpeg / ffprobe，验收跑不了（界面顶部有下载提示）。': 'ffmpeg / ffprobe were not found, so the check cannot run (see the download hint at the top of the window).',
  '自动验收有 {n} 项不通过：{labels}。要不要放行仍由你决定——它不会替你点「成片通过」，也不会拦你。':
    '{n} automatic check(s) failed: {labels}. Whether to pass the final cut is still your call — the check never clicks "Pass final cut" for you, and never blocks you.',
  '成片交给人看之前，先让程序量一遍：{names}。本机 ffmpeg 检查，不花钱、不联网；它不替你裁决。':
    'Before a person watches the final cut, let the program measure it first: {names}. Local ffmpeg checks: no cost, no network; it does not decide for you.',
  '{total} 项：通过 {pass} · 提醒 {warn} · 不通过 {fail} · 没跑 {skipped}': '{total} checks: {pass} passed · {warn} reminders · {fail} failed · {skipped} not run',
  '{time} 验收，用时 {s} 秒': 'checked {time}, took {s} s',
}
