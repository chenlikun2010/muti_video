# Mac mini 客户物理托管与防拷贝安全部署指南

本文档面向起步期（1~20 台客户自备 Mac mini 托管）的安全交付标准流程，通过四道防线确保**客户数据 100% 物理隔离在本机、己方源码与 API 密钥绝不泄露、换机克隆即失效、支持云端一键吊销**：

1. **Nuitka 原生二进制打包 + Next.js 无 SourceMap 构建**：彻底剥离 `.py`、`.tsx`、`.map`、`.git`；
2. **Apple Silicon 硬件指纹 + Ed25519 非对称 License 心跳**：绑定主板 `IOPlatformUUID + IOPlatformSerialNumber`，防整盘克隆与时间篡改；
3. **云端统一 API 代理网关（`app.gateway_server`）**：真实 Gemini / CLIProxy / MiniMax API Key 全部留在己方云服务器，Mac mini 仅通过心跳获取内存态短期 Token（30 分钟有效），支持月度配额熔断与远程一键停用；
4. **macOS 系统级权限封锁**：关闭 SSH / VNC / SMB / AirDrop，开启防火墙 + FileVault 全盘加密，仅经 Cloudflare Tunnel / HTTPS 域名开放统一 Web 页面。

---

## 一、己方云服务器部署（统一 API 代理网关 & 授权中心）

### 1. 生成己方 Ed25519 非对称密钥对（仅执行一次）

```bash
backend/.venv/bin/python deploy/mac_mini/issue_license.py --gen-keys
```

妥善保存输出的：
- `PRIVATE_KEY_B64`：仅用于签发客户 `license.lic`，**绝对禁止拷贝到任何客户 Mac mini**；
- `LICENSE_PUBLIC_KEY_B64`：配置到云端网关与客户 Mac mini 用于验签。

### 2. 云端服务器 `.env` 配置并启动代理网关

```env
LICENSE_PUBLIC_KEY_B64=<上一步生成的公钥>
GATEWAY_ADMIN_SECRET=<高强度管理员密钥>
GATEWAY_SIGNING_SECRET=<64位随机签名密钥>
GATEWAY_TOKEN_TTL_SEC=1800

# 仅保存在己方云服务器的真实上游密钥
CLIPROXY_API_BASE=http://127.0.0.1:8317/v1
CLIPROXY_API_KEY=<真实CLIProxy密钥>
MINIMAX_API_BASE=https://api.minimaxi.com
MINIMAX_API_KEY=<真实MiniMax密钥>
```

启动云端统一 API 代理网关（建议使用 Nginx/Caddy 反代为 `https://gateway.youragency.com`）：

```bash
backend/.venv/bin/uvicorn app.gateway_server:app --app-dir backend --host 0.0.0.0 --port 8400
```

---

## 二、为新客户 Mac mini 采集指纹并签发 License

1. 在客户提供的 Mac mini 上采集硬件指纹：
   ```bash
   python3 deploy/mac_mini/issue_license.py --show-local-fp
   ```
   获取 `machine_id`（形如 `mac-a1b2c3d4...`）。

2. 在己方运维机上签发 90 天硬件绑定授权文件 `license.lic`：
   ```bash
   backend/.venv/bin/python deploy/mac_mini/issue_license.py \
     --private-key "<己方PRIVATE_KEY_B64>" \
     --machine-id "mac-客户机器指纹" \
     --client-id "client_us_001" \
     --client-name "美区个护客户A" \
     --max-stores 10 \
     --days 90 \
     --out ./client_us_001.lic
   ```

3. 在云端网关登记该客户 Mac mini 的月度调用配额：
   ```bash
   curl -X POST https://gateway.youragency.com/api/gateway/admin/devices \
     -H "Content-Type: application/json" \
     -H "X-Gateway-Admin-Secret: <GATEWAY_ADMIN_SECRET>" \
     -d '{"machine_id":"mac-客户机器指纹","client_id":"client_us_001","client_name":"美区个护客户A","quota_limit":5000}'
   ```

---

## 三、构建无源码交付包并部署至客户 Mac mini

1. 预检并构建 Apple Silicon 原生二进制与无 SourceMap 前端包：
   ```bash
   bash deploy/mac_mini/build_nuitka_mac_mini.sh --check
   bash deploy/mac_mini/build_nuitka_mac_mini.sh
   ```
   产物输出至 `dist/mac_mini_release/`，包含 `SHA256SUMS.txt` 完整性校验清单。

2. 拷贝到客户 Mac mini `/opt/aivideofactory/`，放入 `license.lic` 与按 `config/env.mac_mini.template` 填好的 `.env`（**零上游真 API Key**），并安装 `launchd` 开机自启服务：
   ```bash
   sudo cp deploy/mac_mini/com.aivideofactory.backend.plist /Library/LaunchDaemons/
   sudo launchctl load -w /Library/LaunchDaemons/com.aivideofactory.backend.plist
   ```

3. 执行 macOS 权限封锁（仅开放 Web 访问）：
   ```bash
   bash deploy/mac_mini/harden_macos_web_only.sh --audit
   sudo bash deploy/mac_mini/harden_macos_web_only.sh --apply --app-dir /opt/aivideofactory
   ```

---

## 四、远程一键吊销与体面只读熔断

当客户解约或欠费时，在己方运维端执行一条命令即可远程停用该 Mac mini：

```bash
curl -X POST https://gateway.youragency.com/api/gateway/admin/revoke \
  -H "Content-Type: application/json" \
  -H "X-Gateway-Admin-Secret: <GATEWAY_ADMIN_SECRET>" \
  -d '{"machine_id":"mac-客户机器指纹","reason":"合作期满未续费"}'
```

- 云端网关立即拒绝该 Mac mini 的所有模型代理请求（HTTP `403`）；
- Mac mini 下次心跳立即进入只读熔断状态：新建任务/渲染接口返回 HTTP `402`，但客户仍可通过 Web 正常查看与下载已生成的历史视频，兼顾产权保护与商务体面。
