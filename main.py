import re
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star
from astrbot.api import logger

try:
    from astrbot.core.provider.entities import ProviderRequest
except ImportError:
    ProviderRequest = None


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
        self._hook_count = 0  # 诊断计数器
        logger.info(
            f"[multimodal_preprocess] v1.0.1 已加载 | enabled={self.enabled} "
            f"provider='{self.provider_id or '(未配置)'}' "
            f"fail={self.fail_strategy} debug={self.debug}"
        )

    # ==================== 核心钩子 ====================

    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req=None):
        """拦截 LLM 请求，图片→文字转述"""
        self._hook_count += 1

        if not self.enabled:
            logger.debug(f"[multimodal_preprocess] 已禁用，跳过 (hook #{self._hook_count})")
            return

        # 获取 req
        if req is None:
            req = event.get_extra("provider_request")
        if req is None:
            logger.warning(f"[multimodal_preprocess] req 为空，无法处理 (hook #{self._hook_count})")
            return

        image_urls = getattr(req, "image_urls", None)
        img_count = len(image_urls) if image_urls else 0
        logger.info(
            f"[multimodal_preprocess] 钩子触发 #{self._hook_count} | "
            f"图片数={img_count} | umo={event.unified_msg_origin}"
        )

        if not image_urls:
            return

        # 先保存一份原始 image_urls（备份），然后立刻清空 ——
        # 这样即使后续转述失败，主模型也不会收到图片
        original_urls = list(image_urls)
        req.image_urls = []
        self._clean_image_parts(req)
        logger.info(f"[multimodal_preprocess] 已清空 req.image_urls，开始转述 {len(original_urls)} 张图片...")

        # 获取多模态 provider
        provider = self._get_multimodal_provider()
        if not provider:
            logger.warning("[multimodal_preprocess] 多模态 provider 不可用")
            if self.fail_strategy == "notify":
                self._inject_fallback_note(req, "⚠️ 图片转述模型未配置或不可用，图片内容无法识别。")
            return

        # 逐张转述
        descriptions = []
        for idx, img_url in enumerate(original_urls):
            desc = await self._describe_image(provider, img_url, idx + 1)
            if desc:
                descriptions.append(desc)
            else:
                logger.warning(f"[multimodal_preprocess] 图片 {idx+1} 转述失败，跳过")

        # 注入文本
        if descriptions:
            injected = self._build_injected_text(descriptions)
            prompt = getattr(req, "prompt", "") or ""
            req.prompt = f"{injected}\n\n{prompt}" if prompt.strip() else injected
            logger.info(f"[multimodal_preprocess] 已注入 {len(descriptions)} 张图片描述")
            if self.debug:
                logger.debug(f"[multimodal_preprocess] 注入后 prompt 前300字:\n{req.prompt[:300]}")
        else:
            logger.warning("[multimodal_preprocess] 所有图片转述失败")
            if self.fail_strategy == "notify":
                self._inject_fallback_note(req, "⚠️ 图片转述失败，无法识别图片内容，请用文字描述。")

    # ==================== 辅助方法 ====================

    def _get_multimodal_provider(self):
        if not self.provider_id:
            return None
        try:
            provider = self.context.get_provider_by_id(self.provider_id)
            if provider is None:
                logger.warning(f"[multimodal_preprocess] Provider ID '{self.provider_id}' 未找到")
                return None
            modalities = provider.provider_config.get("modalities", None)
            logger.info(
                f"[multimodal_preprocess] Provider '{self.provider_id}' "
                f"modalities={modalities}"
            )
            return provider
        except Exception as e:
            logger.error(f"[multimodal_preprocess] 获取 provider 失败: {e}")
            return None

    async def _describe_image(self, provider, image_url: str, index: int) -> str | None:
        """调用多模态 API，失败时先检查是否 image 不支持"""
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
                return text.strip()
            else:
                logger.warning(f"[multimodal_preprocess] 图片{index} 返回空描述")
                return None
        except Exception as e:
            err_msg = str(e).lower()
            if "image" in err_msg or "1210" in err_msg or "text" in err_msg:
                logger.error(
                    f"[multimodal_preprocess] 图片{index} 转述失败 —— "
                    f"所配置的 Provider 可能不支持 vision/image 输入。"
                    f"请确认 multimodal_provider_id 指向的是支持图片的多模态模型。"
                    f"错误详情: {e}"
                )
            else:
                logger.error(f"[multimodal_preprocess] 图片{index} 转述异常: {e}")
            return None

    def _build_injected_text(self, descriptions: list[str]) -> str:
        parts = ["[系统提示：用户发送了图片，以下为图片内容描述]"]
        for i, desc in enumerate(descriptions):
            parts.append(self.template.format(index=i + 1, description=desc))
        return "\n".join(parts)

    @staticmethod
    def _inject_fallback_note(req, note: str):
        prompt = getattr(req, "prompt", "") or ""
        req.prompt = f"{note}\n\n{prompt}" if prompt.strip() else note

    @staticmethod
    def _clean_image_parts(req):
        """清空 extra_user_content_parts 中的图片引用"""
        parts = getattr(req, "extra_user_content_parts", None)
        if not parts:
            return
        cleaned = []
        for p in parts:
            text = getattr(p, "text", "") if hasattr(p, "text") else str(p)
            if not re.search(r"\[(Image|图片|image)", text):
                cleaned.append(p)
        req.extra_user_content_parts = cleaned
