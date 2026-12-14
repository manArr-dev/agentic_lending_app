"""Generic agent: a Claude tool-use loop that ends in a structured (Pydantic) report."""

from __future__ import annotations

import json
from typing import Callable, Type, TypeVar

import anthropic
from pydantic import BaseModel

from lender import config

T = TypeVar("T", bound=BaseModel)

MAX_TURNS = 10


class AgentError(Exception):
    pass


class Agent:
    def __init__(self, name: str, system_prompt: str, tool_names: list[str],
                 output_model: Type[T], client: anthropic.Anthropic):
        self.name = name
        self.system_prompt = system_prompt
        self.tool_names = tool_names
        self.output_model = output_model
        self.client = client

    def run(self, task: str, tool_schemas: dict[str, dict],
            dispatch: dict[str, Callable[..., dict]], verbose: bool = True) -> T:
        tool_kwargs = ({"tools": [tool_schemas[n] for n in self.tool_names]}
                       if self.tool_names else {})
        messages: list = [{"role": "user", "content": task}]

        for _ in range(MAX_TURNS):
            response = self.client.beta.messages.parse(
                model=config.MODEL,
                max_tokens=16000,
                system=self.system_prompt,
                messages=messages,
                **tool_kwargs,
                output_format=self.output_model,
                output_config={"effort": config.EFFORT},
                betas=[config.FALLBACK_BETA],
                fallbacks="default",
            )

            if response.stop_reason == "refusal":
                raise AgentError(f"{self.name}: model declined the request "
                                 f"({getattr(response.stop_details, 'category', None)}).")
            if response.stop_reason == "max_tokens":
                raise AgentError(f"{self.name}: response hit max_tokens.")

            if response.stop_reason == "tool_use":
                messages.append({"role": "assistant", "content": response.content})
                results = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue
                    if verbose:
                        print(f"    [{self.name}] -> tool: {block.name}({json.dumps(block.input)})")
                    results.append(self._execute(block, dispatch))
                messages.append({"role": "user", "content": results})
                continue

            if response.parsed_output is None:
                raise AgentError(f"{self.name}: no structured report returned "
                                 f"(stop_reason={response.stop_reason}).")
            return response.parsed_output

        raise AgentError(f"{self.name}: exceeded {MAX_TURNS} turns.")

    def _execute(self, block, dispatch) -> dict:
        fn = dispatch.get(block.name)
        if fn is None or block.name not in self.tool_names:
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                    "content": f"Tool '{block.name}' is not available to {self.name}."}
        try:
            output = fn(**(block.input or {}))
            return {"type": "tool_result", "tool_use_id": block.id,
                    "content": json.dumps(output, default=str)}
        except Exception as e:  # report tool failures back to the model
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                    "content": f"{type(e).__name__}: {e}"}
