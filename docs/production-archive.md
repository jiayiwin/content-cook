# 外部制作归档

已在其他工具完成的视频项目，可以作为只读制作归档在短剧工作台中回看。它保存真实的生成版本、采用片段、提示词、剪辑参数、参考图和成片，不把外部历史写成原生运行账本，也不自动提交生成或记录人工审片通过。

项目仍放在 `content/story_video/<id>.json`，使用合法的短剧 spec 作为项目索引，增加 `"production_archive": true`。实际制作记录放在 `<output_root>/manifests/production.json`。`dur` 保留生成秒数；精确的小数时间线、裁画和变速以制作记录为准。

界面入口为 `#/drama/p/<id>/overview`，提供概览、角色与场景、镜头、生产记录和成片。普通项目也能打开“生产记录”，没有记录时显示空状态。归档项目禁止原地生成和编辑，可以沿用现有项目归档删除入口。

## 制作记录格式

```json
{
  "schema_version": 1,
  "origin": "external",
  "title": "示例作品",
  "description": "制作意图与故事简介",
  "stats": {"shot_count": 1, "task_count": 2, "retake_count": 1, "total_credits": 20},
  "format": {"width": 1280, "height": 720, "fps": 24, "duration": 3},
  "final_file": "final",
  "audio_file": "song",
  "stages": [{"title": "设计", "description": "已完成的实际工作"}],
  "shots": [{
    "id": "S01", "title": "窗外的风", "start": 0, "end": 3, "duration": 3,
    "source_duration": 4, "in_point": 0.5, "out_point": 3.8, "speed": 1.1,
    "model": "example-video", "prompt": "实际提交的提示词",
    "video_file": "source-1", "edit_file": "edit-1", "frame_file": "frame-1",
    "review": "取舍与剪辑说明",
    "attempts": [{"id": "take-1", "model": "example-video", "selected": true,
                  "credits": 10, "reason": "采用原因", "video_file": "source-1", "prompt": "实际提示词"}]
  }],
  "references": [{"id": "room", "title": "木屋", "kind": "scene", "file": "room"}],
  "documents": [{"id": "notes", "title": "制作说明", "file": "notes"}],
  "validation": {},
  "files": {
    "final": {"path": "DEMO_post.mp4", "media_type": "video/mp4"},
    "song": {"path": "audio/song.m4a", "media_type": "audio/mp4"},
    "source-1": {"path": "source_video/S01.mp4", "media_type": "video/mp4"},
    "edit-1": {"path": "edits/S01.mp4", "media_type": "video/mp4"},
    "frame-1": {"path": "01_frames/S01.png", "media_type": "image/png"},
    "room": {"path": "references/room.png", "media_type": "image/png"},
    "notes": {"path": "documents/notes.md", "media_type": "text/markdown"}
  }
}
```

`files` 的路径相对当前项目输出目录，只接受该目录内的现存文件。绝对路径、目录穿越、目录外链接及 HTML 等可执行网页格式不提供预览。不在文件表中的文件无法通过制作资料接口读取。不要导入凭据、服务响应中的签名下载链接或外部工具配置；只保存需要回看的任务信息。

`GET /api/episodes/storyvideo/<id>/production` 返回制作记录，将 `*_file` 转成 `*_url`、`file` 转成 `url`，隐藏文件表及磁盘路径。文件地址为 `/production/file/<file_id>`，视频支持浏览器 Range 请求，可拖动播放。标准 `<id>_post.mp4` / `<id>_final.mp4` 和 `01_frames/<shot>.png` 也可供项目列表及封面使用。

提交时间不详时留空；不要用导入时间代替历史提交时间。外部审片记录可作为说明和证据展示，不冒充工作台的原生 QC 裁决。
