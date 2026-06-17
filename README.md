# astrbot-plugin-multimodal_preprocess

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![AstrBot](https://img.shields.io/badge/AstrBot-plugin-6c5ce7.svg)](https://github.com/AstrBotDevs/AstrBot)

多模态前置处理 —— 拦截图片→多模态转述→纯文本注入主模型。

## 解决的问题

DeepSeek 等纯文本 LLM 无法理解图片。但 AstrBot 的消息管道仍会将图片直接传给主模型，导致：

- 模型错误解析图片二进制/URL
- 产生幻觉或异常回复
- 配置的"图像转述模型"未被稳定触发

**本插件在图片进入主模型之前拦截，先通过多模态 API 转述为文字，再注入上下文。主模型永远只看到纯文本。**

## 工作流程

```
用户发图片
    │
    ▼
AstrBot 提取 Image 组件 → req.image_urls
    │
    ▼
┌─────────────────────────────┐
│  本插件 on_llm_request 钩子  │
│                             │
│ 1. 检测 req.image_urls      │
│ 2. 逐一调用多模态API转述     │
│ 3. 注入文字描述到 req.prompt │
│ 4. 清空 req.image_urls      │
└─────────────────────────────┘
    │
    ▼
主模型（DeepSeek等）只收到纯文本 ✅
```

## 安装

```bash
cd ~/.astrbot/data/plugins
git clone https://github.com/Nya-Nya-Hoshino/astrbot_plugin_multimodal_preprocess.git multimodal_preprocess
# 重启 AstrBot
```

## 配置

WebUI → 插件管理 → multimodal_preprocess：

| 配置项 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `enabled` | bool | true | 是否启用图片拦截转述 |
| `multimodal_provider_id` | string | (空) | **必填**：支持 vision 的 LLM Provider ID |
| `description_template` | string | 见下方 | 描述注入模板 |
| `fail_strategy` | string | notify | 失败策略: `skip`(跳过) / `notify`(提示) |
| `debug_mode` | bool | false | 输出拦截、转述、注入详细日志 |

## Provider 配置

在 AstrBot 中额外配置一个支持 vision 的模型（如 GPT-4o、Gemini 2.0 Flash、Qwen-VL 等），记下其 Provider ID 填入 `multimodal_provider_id`。

## 降级策略

| 策略 | 行为 |
|---|---|
| `notify` | 在消息前追加"图片转述失败"提示，主模型可见 |
| `skip` | 静默移除图片，不添加任何提示 |

## 兼容性

- 主模型：DeepSeek / 任意纯文本 LLM ✅
- 转述模型：支持 vision 的 OpenAI 兼容 API ✅
- 消息结构：单图/多图/图文混合 ✅

## 许可证

MIT License
