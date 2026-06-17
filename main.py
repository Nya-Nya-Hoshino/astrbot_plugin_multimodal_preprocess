import re
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star
from astrbot.api import logger

try:
    from astrbot.core.provider.entities import ProviderRequest
except ImportError:
    ProviderRequest = None

# 尝试导入 TextPart 用于过滤 extra_user_content_parts
try:
    from astrbot.core.agent.message import TextPart
except ImportError:
    TextPart = None


class Main(Star):
    def __init__(self, context: Context, config: dict = None):
        super().__init__(context)
        self.config = config or {}
        self.enabled = self.config.get("enabled", True)
        self.provider_id = self.config.get("multimodal_provider_id", "").strip()
        self.template = self.config.get(
            "description_template",
            "[用户发送了图片]\n图片{index}内容描述：{description}"
        )
        self.fail_strategy = self.config.get("fail_strategy", "notify")
        self.debug = self.config.get("debug_mode", False)
        logger.info(
            f"[multimodal_preprocess] 已加载 | enabled={self.enabled} "
            f"provider={self.provider_id or '(未配置)'} "
            f"fail={self.fail_strategy} debug={self.debug}"
        )

    # ==================== 核心钩子 ====================

    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req=None):
        """
        在 LLM 请求发送前拦截，将图片替换为文字描述。
        钩子签名: on_llm_request(event, req: ProviderRequest)
        """
        if not self.enabled:
            return

        if req is None:
            # 尝试从 event extra 取
            req = event.get_extra("provider_request")
            if req is None:
                return

        image_urls = getattr(req, "image_urls", None)
        if not image_urls:
            return  # 没有图片，无需处理

        logger.info(f"[multimodal_preprocess] 检测到 {len(image_urls)} 张图片，开始转述...")

        # 1. 获取多模态 provider
        provider = self._get_multimodal_provider()
        if not provider:
            logger.warning("[multimodal_preprocess] 多模态 provider 不可用，跳过图片处理")
            if self.fail_strategy == "notify":
                self._inject_fallback_note(req, "⚠️ 图片转述模型不可用，图片内容无法识别。")
            req.image_urls = []
            self._clean_image_parts(req)
            return

        # 2. 逐张图片转述
        descriptions = []
        for idx, img_url in enumerate(image_urls):
            desc = await self._describe_image(provider, img_url, idx + 1)
            if desc:
                descriptions.append(desc)
            else:
                logger.warning(f"[multimodal_preprocess] 图片 {idx+1} 转述失败")

        # 3. 注入文本描述
        if descriptions:
            injected = self._build_injected_text(descriptions)
            original_prompt = getattr(req, "prompt", "") or ""
            if original_prompt.strip():
                req.prompt = f"{injected}\n\n{original_prompt}"
            else:
                req.prompt = injected
            logger.info(f"[multimodal_preprocess] 已将 {len(descriptions)} 张图片转述注入 prompt")
            if self.debug:
                logger.debug(f"[multimodal_preprocess] 注入后 prompt 前300字: {req.prompt[:300]}")
        else:
            logger.warning("[multimodal_preprocess] 所有图片转述失败")
            if self.fail_strategy == "notify":
                self._inject_fallback_note(req, "⚠️ 图片转述失败，无法识别图片内容，请用文字描述图片。")

        # 4. 清除原始图片引用
        req.image_urls = []
        self._clean_image_parts(req)

    # ==================== 辅助方法 ====================

    def _get_multimodal_provider(self):
        """获取配置的多模态 provider"""
        if not self.provider_id:
            logger.warning("[multimodal_preprocess] 未配置 multimodal_provider_id")
            return None
        try:
            provider = self.context.get_provider_by_id(self.provider_id)
            return provider
        except Exception as e:
            logger.error(f"[multimodal_preprocess] 获取 provider 失败: {e}")
            return None

    async def _describe_image(self, provider, image_url: str, index: int) -> str | None:
        """调用多模态 API 描述单张图片"""
        try:
            result = await provider.text_chat(
                system_prompt=(
                    "你是一个图片内容描述助手。请用中文详细描述这张图片的内容，"
                    "包括：场景、人物、动作、物体、文字（如有OCR）、氛围。"
                    "只输出描述，不要加前缀或解释。"
                ),
                prompt="请描述这张图片。",
                image_urls=[image_url],
            )
            text = (
                result.completion_text
                if hasattr(result, "completion_text")
                else str(result)
            )
            if text and text.strip():
                logger.info(f"[multimodal_preprocess] 图片{index} 转述成功 ({len(text)}字)")
                if self.debug:
                    logger.debug(f"[multimodal_preprocess] 图片{index} 描述: {text[:200]}")
                return text.strip()
            else:
                logger.warning(f"[multimodal_preprocess] 图片{index} 返回空描述")
                return None
        except Exception as e:
            logger.error(f"[multimodal_preprocess] 图片{index} 转述异常: {e}")
            return None

    def _build_injected_text(self, descriptions: list[str]) -> str:
        """根据模板构建注入文本"""
        parts = ["[系统提示：用户发送了图片，以下为图片内容描述]"]
        for i, desc in enumerate(descriptions):
            text = self.template.format(index=i + 1, description=desc)
            parts.append(text)
        return "\n".join(parts)

    @staticmethod
    def _inject_fallback_note(req, note: str):
        """在 prompt 前注入降级提示"""
        original = getattr(req, "prompt", "") or ""
        req.prompt = f"{note}\n\n{original}" if original.strip() else note

    @staticmethod
    def _clean_image_parts(req):
        """清理 extra_user_content_parts 中的图片引用"""
        parts = getattr(req, "extra_user_content_parts", None)
        if not parts:
            return
        # 过滤掉包含 Image Attachment 或 [Image 的 TextPart
        cleaned = []
        for p in parts:
            text = getattr(p, "text", "") if hasattr(p, "text") else str(p)
            if not re.search(r"\[(Image|图片)", text):
                cleaned.append(p)
        req.extra_user_content_parts = cleaned
