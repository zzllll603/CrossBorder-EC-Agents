"""DeepSeek message serialization for thinking-mode tool calls."""

from typing import Any

from langchain_core.language_models import LanguageModelInput
from langchain_deepseek import ChatDeepSeek


class DeepSeekChatModel(ChatDeepSeek):
    def _get_request_payload(
        self, input_: LanguageModelInput, *, stop: list[str] | None = None, **kwargs: Any,
    ) -> dict:
        messages = self._convert_input(input_).to_messages()
        payload = super()._get_request_payload(messages, stop=stop, **kwargs)
        thinking = (payload.get("extra_body") or {}).get("thinking", {})
        if thinking.get("type") != "enabled" or not payload.get("tools"):
            return payload

        # The SDK captures reasoning_content on responses but drops it when
        # building the next request. DeepSeek requires it for assistant history.
        for message, serialized in zip(messages, payload["messages"], strict=True):
            if serialized["role"] == "assistant":
                # A review call scheduled by the workflow has no model reasoning.
                serialized["reasoning_content"] = message.additional_kwargs.get("reasoning_content") or ""
        return payload
