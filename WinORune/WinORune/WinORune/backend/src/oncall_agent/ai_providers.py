"""
Unified AI provider module supporting multiple AI services.
Supports: Anthropic Claude, Google Gemini, Groq, OpenRouter
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)


class AIProvider:
    """Base class for AI providers."""

    def __init__(self, config):
        self.config = config
        self.client = None
        self.model = None

    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2000) -> str:
        """Generate AI response. Must be implemented by subclasses."""
        raise NotImplementedError

    async def close(self):
        """Close the client connection."""
        if self.client:
            try:
                if hasattr(self.client, "close"):
                    await self.client.close()
            except Exception as e:
                logger.warning(f"Error closing AI client: {e}")


class GeminiProvider(AIProvider):
    """Google Gemini provider (FREE - recommended)."""

    def __init__(self, config):
        super().__init__(config)
        try:
            import google.generativeai as genai

            if not config.gemini_api_key:
                raise ValueError("GEMINI_API_KEY not set")

            genai.configure(api_key=config.gemini_api_key)
            self.client = genai
            self.model = genai.GenerativeModel(
                model_name=config.gemini_model,
                generation_config={
                    "max_output_tokens": 2000,
                    "temperature": 0.7,
                },
            )
            logger.info(f"Initialized Gemini provider with model: {config.gemini_model}")
        except Exception as e:
            logger.error(f"Failed to initialize Gemini: {e}")
            self.client = None
            self.model = None

    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2000) -> str:
        if not self.model:
            raise ValueError("Gemini client not initialized")

        try:
            # Gemini doesn't have system prompts in the same way, so combine
            full_prompt = f"{system}\n\n{prompt}" if system else prompt

            response = self.model.generate_content(
                full_prompt,
                generation_config={"max_output_tokens": max_tokens, "temperature": 0.7},
            )
            return response.text
        except Exception as e:
            logger.error(f"Gemini generation error: {e}")
            raise


class GroqProvider(AIProvider):
    """Groq provider (FREE - very fast)."""

    def __init__(self, config):
        super().__init__(config)
        try:
            from groq import AsyncGroq

            if not config.groq_api_key:
                raise ValueError("GROQ_API_KEY not set")

            self.client = AsyncGroq(api_key=config.groq_api_key)
            self.model = config.groq_model
            logger.info(f"Initialized Groq provider with model: {config.groq_model}")
        except ImportError:
            logger.warning("groq package not installed. Run: pip install groq")
            self.client = None
        except Exception as e:
            logger.error(f"Failed to initialize Groq: {e}")
            self.client = None

    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2000) -> str:
        if not self.client:
            raise ValueError("Groq client not initialized")

        try:
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": prompt})

            response = await self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=0.7,
            )
            msg = response.choices[0].message
            content = getattr(msg, "content", None)
            if not content:
                content = getattr(msg, "reasoning", None)
            return content or ""
        except Exception as e:
            logger.error(f"Groq generation error: {e}")
            raise


class OpenRouterProvider(AIProvider):
    """OpenRouter provider (FREE models available)."""

    def __init__(self, config):
        super().__init__(config)
        try:
            from openai import AsyncOpenAI

            if not config.openrouter_api_key:
                raise ValueError("OPENROUTER_API_KEY not set")

            self.client = AsyncOpenAI(
                base_url="https://openrouter.ai/api/v1",
                api_key=config.openrouter_api_key,
            )
            self.model = config.openrouter_model
            logger.info(f"Initialized OpenRouter provider with model: {config.openrouter_model}")
        except ImportError:
            logger.warning("openai package not installed")
            self.client = None
        except Exception as e:
            logger.error(f"Failed to initialize OpenRouter: {e}")
            self.client = None

    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2000) -> str:
        if not self.client:
            raise ValueError("OpenRouter client not initialized")

        try:
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": prompt})

            response = await self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=0.7,
            )
            return response.choices[0].message.content
        except Exception as e:
            logger.error(f"OpenRouter generation error: {e}")
            raise


class AnthropicProvider(AIProvider):
    """Anthropic Claude provider (paid)."""

    def __init__(self, config):
        super().__init__(config)
        try:
            from anthropic import AsyncAnthropic

            if not config.anthropic_api_key:
                raise ValueError("ANTHROPIC_API_KEY not set")

            self.client = AsyncAnthropic(api_key=config.anthropic_api_key)
            self.model = config.claude_model
            logger.info(f"Initialized Anthropic provider with model: {config.claude_model}")
        except ImportError:
            logger.warning("anthropic package not installed")
            self.client = None
        except Exception as e:
            logger.error(f"Failed to initialize Anthropic: {e}")
            self.client = None

    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2000) -> str:
        if not self.client:
            raise ValueError("Anthropic client not initialized")

        try:
            kwargs = {
                "model": self.model,
                "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            }
            if system:
                kwargs["system"] = system

            response = await self.client.messages.create(**kwargs)
            return response.content[0].text
        except Exception as e:
            logger.error(f"Anthropic generation error: {e}")
            raise


def get_ai_provider(config) -> AIProvider:
    """
    Factory function to get the configured AI provider.
    Priority: Gemini > Groq > OpenRouter > Anthropic
    """
    provider_name = getattr(config, "ai_provider", "gemini").lower()

    # If a specific provider is requested, try that first
    if provider_name == "gemini" and config.gemini_api_key:
        return GeminiProvider(config)
    elif provider_name == "groq" and config.groq_api_key:
        return GroqProvider(config)
    elif provider_name == "openrouter" and config.openrouter_api_key:
        return OpenRouterProvider(config)
    elif provider_name == "anthropic" and config.anthropic_api_key:
        return AnthropicProvider(config)

    # Auto-detect: try free providers in order
    if config.gemini_api_key:
        logger.info("Auto-selecting Gemini provider (API key found)")
        return GeminiProvider(config)
    elif config.groq_api_key:
        logger.info("Auto-selecting Groq provider (API key found)")
        return GroqProvider(config)
    elif config.openrouter_api_key:
        logger.info("Auto-selecting OpenRouter provider (API key found)")
        return OpenRouterProvider(config)
    elif config.anthropic_api_key:
        logger.info("Auto-selecting Anthropic provider (API key found)")
        return AnthropicProvider(config)

    logger.warning("No AI provider API key configured - will use test mode")
    return None
