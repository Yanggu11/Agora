"""Small human-readable readiness report. Child processes keep RSS counters independent."""
import json
import shutil
import subprocess
import sys
from backend.core.storage import ROOT, MB, guard, StorageLimit, tree_bytes

HINT = {
    "CLI_MISSING": "未找到官方 CLI",
    "AUTH_REQUIRED": "CLI 未确认登录",
    "SUBSCRIPTION_UNVERIFIED": "订阅来源待核验",
    "PERMISSION_DENIED": "当前环境权限不足",
    "TIMEOUT": "超时，已中止",
    "NETWORK_ERROR": "网络不可达",
}


def main():
    try:
        data = guard(ROOT / "data")
    except StorageLimit as e:
        print(f"磁盘保护已触发，跳过所有 CLI 检查。{e}")
        return 2
    size = tree_bytes(ROOT, allocated=True)
    free = shutil.disk_usage(ROOT).free
    print(f"Agora · 本地预检 | 卷可用 {free/1024**3:.1f} GiB | 项目已分配 {size/1024:.0f} KiB"
          f" | 数据 {data['bytes']/MB:.2f}/{data['limit']/MB:.0f} MB")
    print("本次不发送模型问题。外部目录包含既有配置和历史，仅统计占用。")
    failed = False
    for name, title in (("codex", "Codex"), ("claude", "Claude Code"), ("gemini", "Antigravity")):
        print(f"\n{title}", flush=True)
        result = subprocess.run([sys.executable, "-B", "-m", "spikes.test_" + name],
                                stdout=subprocess.PIPE, text=True)
        if result.returncode:
            failed = True
        events = [json.loads(line) for line in result.stdout.splitlines()]
        row = {k: v for event in events for k, v in event.items()}
        if "version" in row:
            print("  版本", row["version"])
        if row.get("chatgpt_login"):
            print("  已检测到 ChatGPT 登录")
        if row.get("offline_resume"):
            print("  已通过匿名握手与跨进程会话恢复检查")
        if row.get("cache_before_bytes") is not None:
            print(f"  外部目录 {row['cache_before_bytes']/MB:.1f} MB")
        if result.returncode:
            code = row.get("code", "CHECK_FAILED")
            print("  " + HINT.get(code, code))
            if code == "AUTH_REQUIRED" and name == "claude":
                print("  可用 ./agora claude-login 进入官方登录流程")
            if code == "CLI_MISSING" and name == "gemini":
                print("  官方安装说明 https://antigravity.google/docs/getting-started/?tab=cli")
        elif row.get("status") == "CLI_ONLY":
            print("  已安装。请用 agy models 确认模型 ID，再运行 ./agora gemini --model <ID>")
            failed = True
        else:
            print("  预检通过，尚未实聊")
    return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
