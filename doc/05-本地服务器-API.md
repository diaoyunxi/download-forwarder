> [← 返回文档目录](../README.md) ｜ 本分册由 `README.md` 的「本地服务器 API」章节拆分而来。

## 本地服务器 API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/ping` | 健康检查，返回版本、平台、可用程序、`auth_required` 字段（v1.9.0） |
| GET | `/config` | 获取服务器配置（v1.8.0 起含 `auto_ffmpeg_streams`；v1.9.0 起含 `auth_enabled`，不回传 `auth_token`） |
| POST | `/config` | 更新服务器配置（部分字段，v1.9.0 起支持 `auth_token`） |
| POST | `/config/reset` | 重置服务器配置为默认值 |
| POST | `/download` | 提交下载任务（支持 `cookies` / `headers` / `proxy` 字段，v1.6.0；自动分类 v1.7.0；流媒体自动路由至 ffmpeg，v1.8.0；aria2c 下载器，v1.9.0） |
| POST | `/batch` | 批量提交下载任务（v1.7.0，请求体含 `urls` 数组；v1.8.0 起流媒体自动路由至 ffmpeg） |
| GET | `/tasks` | 获取活动任务列表（v1.9.0，返回运行中 / 最近完成的任务及其状态） |
| POST | `/cancel` | 取消一个或多个下载任务（v1.9.0，请求体含 `task_id` 或 `task_ids` 数组） |
| GET | `/check?url=...` | 预检文件大小 / 文件名 / 类型（v1.7.0，HEAD 失败自动回退 Range GET） |
| GET | `/history` | 获取下载历史（v1.7.0 起每条记录含 `category` 字段） |
| POST | `/history/clear` | 清空下载历史 |
| GET | `/stats` | 获取下载统计 |
| GET | `/logs?limit=N` | 获取最近 N 条服务器日志（1-500，默认 50） |
| GET | `/export?format=json\|csv` | 导出历史 |

> v1.9.0：当 `auth_token` 配置非空时，除 `/ping` 和 OPTIONS 外的所有端点都需要 `Authorization: Bearer <token>` 头部（或 `?token=...` 查询参数）。

### `/download` 请求体（v1.6.0）

```json
{
  "url": "https://example.com/file.zip",
  "filename": "file.zip",
  "program": "wget",
  "arguments": "-c",
  "speed_limit": 0,
  "concurrent_limit": 5,
  "manual": false,
  "source": "auto",
  "cookies": "session=abc; token=xyz",
  "headers": { "Referer": "https://example.com", "User-Agent": "Mozilla/5.0 ..." },
  "proxy": "http://127.0.0.1:7890"
}
```

> `cookies` / `headers` / `proxy` 由浏览器扩展自动捕获并下发；直接调用 API 时如未提供，服务器会回退到自身配置中的 `proxy_url` / `custom_referer` / `custom_user_agent`。

> v1.8.0：`program` 可选值新增 `ffmpeg`（适合 M3U8 / HLS / DASH 流媒体）。当配置 `auto_ffmpeg_streams=true`（默认）且 URL 为 `.m3u8` / `.m3u` / `.mpd`、且 ffmpeg 已安装时，服务端会自动改用 ffmpeg，无需在请求中显式指定。

> v1.9.0：`program` 可选值新增 `aria2c`（多连接高速下载）。aria2c 支持 16 路并发连接（`-x16 -s16`）、断点续传（`-c`）、自动转发 Cookie / 自定义请求头 / 代理。下载响应中新增 `task_id` 和 `pid` 字段，可用于后续取消。

### `/batch` 请求体（v1.7.0）

```json
{
  "urls": [
    "https://example.com/file1.zip",
    "https://example.com/file2.pdf"
  ],
  "program": "wget",
  "arguments": "-c",
  "speed_limit": 0,
  "concurrent_limit": 5,
  "manual": true,
  "source": "batch",
  "cookies": "session=abc; token=xyz",
  "headers": { "Referer": "https://example.com", "User-Agent": "Mozilla/5.0 ..." },
  "proxy": "http://127.0.0.1:7890"
}
```

响应：

```json
{
  "status": "ok",
  "total": 2,
  "success": 2,
  "failed": 0,
  "results": [
    { "url": "https://example.com/file1.zip", "status": "success", "message": "Download started via wget", "program": "wget", "filename": "file1.zip" },
    { "url": "https://example.com/file2.pdf", "status": "success", "message": "Download started via wget", "program": "wget", "filename": "file2.pdf" }
  ]
}
```

### `/check` 响应（v1.7.0）

```
GET /check?url=https://example.com/file.zip
```

```json
{
  "status": "ok",
  "url": "https://example.com/file.zip",
  "final_url": "https://cdn.example.com/real-file.zip",
  "filename": "real-file.zip",
  "size": 1048576,
  "size_human": "1.00 MB",
  "content_type": "application/zip",
  "redirected": true
}
```

### `/tasks` 响应（v1.9.0）

```
GET /tasks
```

```json
{
  "status": "ok",
  "tasks": [
    {
      "task_id": "a1b2c3d4e5f6",
      "pid": 12345,
      "url": "https://example.com/large-file.zip",
      "program": "aria2c",
      "filename": "large-file.zip",
      "source": "auto",
      "started_at": "2026-07-02 14:30:00",
      "started_ts": 1782933000.0,
      "status": "running",
      "ended_at": "",
      "ended_ts": 0.0,
      "exit_code": null
    }
  ]
}
```

### `/cancel` 请求与响应（v1.9.0）

```
POST /cancel
```

请求体（支持单个或批量）：

```json
{
  "task_ids": ["a1b2c3d4e5f6", "b2c3d4e5f6g7"]
}
```

或单个任务：

```json
{
  "task_id": "a1b2c3d4e5f6"
}
```

响应：

```json
{
  "status": "ok",
  "cancelled": 2,
  "failed": 0,
  "results": [
    { "task_id": "a1b2c3d4e5f6", "ok": true, "message": "cancelled" },
    { "task_id": "b2c3d4e5f6g7", "ok": true, "message": "cancelled" }
  ]
}
```
