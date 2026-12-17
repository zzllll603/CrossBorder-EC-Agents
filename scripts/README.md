# Windows 多服务启动脚本

在项目根目录的 CMD 中运行：

```cmd
scripts\start-all.cmd
```

它会在独立 CMD 窗口中启动跨境 MCP、Agent Web API、RAG 入库 Worker 和前端。日志会实时显示，并追加到根目录的 `logs/`。

- `logs/mcp_server.log`
- `logs/web_api.log`
- `logs/rag_worker.log`
- `logs/frontend.log`

跨境平台需要可用的 MongoDB 和已初始化的 RAG 服务。部署及配置见 [RAG 文档](../docs/RAG.md)。旧 ERP 服务可以单独启动，它仍需要自己的 MySQL 业务库。

也可以单独启动一个服务：

```cmd
scripts\run-service.cmd erp
scripts\run-service.cmd mcp
scripts\run-service.cmd api
scripts\run-service.cmd rag
scripts\run-service.cmd frontend
```

在每个服务窗口按 `Ctrl+C`，等窗口退出后即可重新运行 `scripts\start-all.cmd`。Windows 启动器会让服务及其子进程随窗口停止，每项服务只允许一个脚本启动的实例。启动脚本使用前端端口 `3000`。日志会追加写入 `logs/`，启动失败时可查看最新一段记录。

旧版已停止的预热容器可在项目根目录先预览，再按需删除。工具检查容器名、镜像、命令和挂载，只删除符合条件的已退出容器。

```cmd
.venv\Scripts\python.exe -m src.agent.backends.sandbox_cleanup
.venv\Scripts\python.exe -m src.agent.backends.sandbox_cleanup --apply
```
