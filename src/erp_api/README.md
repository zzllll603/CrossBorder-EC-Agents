# 本地 MySQL ERP API

本服务把 `src/motorparts_db.sql` 的 MySQL 数据暴露为现有 MCP Server 所需的 REST API，默认监听 `8081`。如果 Windows 保留了 `8081`，将 `ERP_API_PORT` 和 `ERP_BASE_URL` 一起改为同一个可用端口，例如 `8181`。

## 配置

在项目根目录 `.env` 添加（不要把真实密码提交到 Git）：

```dotenv
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your-password
MYSQL_DATABASE=motorparts_db
```

## 导入与启动（CMD）

MySQL 8 中先创建目标库，再导入样本数据：

```cmd
mysql -u root -p -e "CREATE DATABASE IF NOT EXISTS motorparts_db CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
mysql -u root -p motorparts_db < src\motorparts_db.sql
```

安装新增驱动后启动：

```cmd
pip install -r requirements.txt
python -m src.erp_api.main
```

检查：

```cmd
curl http://127.0.0.1:8081/health
```

保持 `ERP_BASE_URL=http://localhost:8081`，重启 MCP Server 后即可调用。
