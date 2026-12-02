import random
import re
import os
import logging
import asyncio
import time
from apscheduler.schedulers.background import BackgroundScheduler
from app.utils.logging import format_log_message
import app.config.settings as settings

logger = logging.getLogger("my_logger")


class APIKeyManager:
    def __init__(self):
        self.api_keys = re.findall(r"AIzaSy[a-zA-Z0-9_-]{33}", settings.GEMINI_API_KEYS)
        # 加载更多 GEMINI_API_KEYS
        for i in range(1, 99):
            if keys := os.environ.get(f"GEMINI_API_KEYS_{i}", ""):
                self.api_keys += re.findall(r"AIzaSy[a-zA-Z0-9_-]{33}", keys)
            else:
                break

        self.key_stack = []  # 初始化密钥栈
        self._cooldowns = {}  # 单调时间戳记录 {api_key: cooldown_until_monotonic}
        self._error_streaks = {}  # 轻量记录连续 429/异常次数，用于短退避
        self._reset_key_stack()  # 初始化时创建随机密钥栈
        self.scheduler = BackgroundScheduler()
        self.scheduler.start()
        self.lock = asyncio.Lock()  # Added lock

    def _cleanup_expired_cooldowns(self, now: float):
        expired = [k for k, until in self._cooldowns.items() if until <= now]
        for k in expired:
            self._cooldowns.pop(k, None)

    def cooldown_key(self, api_key: str, duration: float = 45.0, reason: str = ""):
        """为 Key 设置短时冷却（按单调时钟记录，轻量无额外线程）。"""
        if not api_key:
            return
        now = time.monotonic()
        self._cleanup_expired_cooldowns(now)
        streak = self._error_streaks.get(api_key, 0) + 1
        self._error_streaks[api_key] = streak
        # 轻量退避，上限不超过 180 秒，避免长期误封
        effective_duration = min(duration * (1.5 ** min(streak - 1, 3)), 180.0)
        self._cooldowns[api_key] = now + effective_duration
        log_msg = format_log_message(
            "WARNING",
            f"{api_key[:8]}... 冷却 {effective_duration:.1f}s ({reason or 'rate_limit'})",
        )
        logger.warning(log_msg)

    def clear_key_cooldown(self, api_key: str):
        if not api_key:
            return
        self._cooldowns.pop(api_key, None)
        self._error_streaks.pop(api_key, None)

    def _reset_key_stack(self):
        """创建并随机化密钥栈"""
        shuffled_keys = self.api_keys[:]  # 创建 api_keys 的副本以避免直接修改原列表
        random.shuffle(shuffled_keys)
        self.key_stack = shuffled_keys

    async def get_available_key(self):
        """从栈顶获取可用密钥（优先跳过冷却中的 Key），若栈空则重新生成"""
        async with self.lock:
            now = time.monotonic()
            self._cleanup_expired_cooldowns(now)

            if not self.key_stack:
                self._reset_key_stack()

            # 尝试在当前栈中找到未处于冷却期的 Key
            deferred_cooling_keys = []
            while self.key_stack:
                candidate = self.key_stack.pop()
                if self._cooldowns.get(candidate, 0.0) <= now:
                    # 将此前被跳过的冷却 Key 放回栈底，保持轻量轮转
                    for cooled in reversed(deferred_cooling_keys):
                        self.key_stack.insert(0, cooled)
                    return candidate
                deferred_cooling_keys.append(candidate)

            # 若全部都在冷却中，回退返回最早冷却到期的 Key（并把其余放回）
            if deferred_cooling_keys:
                deferred_cooling_keys.sort(key=lambda k: self._cooldowns.get(k, 0.0))
                earliest_key = deferred_cooling_keys[0]
                for cooled in reversed(deferred_cooling_keys[1:]):
                    self.key_stack.insert(0, cooled)
                return earliest_key

            # 如果没有可用的API密钥，记录错误
            if not self.api_keys:
                log_msg = format_log_message("ERROR", "没有配置任何 API 密钥！")
                logger.error(log_msg)
            log_msg = format_log_message("ERROR", "没有可用的API密钥！")
            logger.error(log_msg)
            return None

    def show_all_keys(self):
        log_msg = format_log_message(
            "INFO", f"当前可用API key个数: {len(self.api_keys)} "
        )
        logger.info(log_msg)
        for i, api_key in enumerate(self.api_keys):
            log_msg = format_log_message(
                "INFO", f"API Key{i}: {api_key[:8]}...{api_key[-3:]}"
            )
            logger.info(log_msg)

    # def blacklist_key(self, key):
    #     log_msg = format_log_message('WARNING', f"{key[:8]} → 暂时禁用 {self.api_key_blacklist_duration} 秒")
    #     logger.warning(log_msg)
    #     self.api_key_blacklist.add(key)
    #     self.scheduler.add_job(lambda: self.api_key_blacklist.discard(key), 'date',
    #                            run_date=datetime.now() + timedelta(seconds=self.api_key_blacklist_duration))


async def test_api_key(api_key: str) -> bool:
    """
    测试 API 密钥是否有效。
    """
    try:
        import httpx

        url = "https://generativelanguage.googleapis.com/v1beta/models?key={}".format(
            api_key
        )
        async with httpx.AsyncClient() as client:
            response = await client.get(url)
            response.raise_for_status()
            return True
    except Exception:
        return False
