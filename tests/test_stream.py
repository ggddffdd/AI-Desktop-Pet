import json
import unittest
from unittest.mock import patch

from app import ai_client


def sse(obj):
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


class FakeResponse:
    def __init__(self, body=b"", lines=None, content_type="text/event-stream"):
        self._body = body
        self._lines = lines or []
        self.headers = {"Content-Type": content_type}

    def read(self):
        return self._body

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class SseParserTests(unittest.TestCase):
    def test_content_and_tool_call_accumulation(self):
        lines = [
            sse({"choices": [{"delta": {"content": "你"}}]}),
            sse({"choices": [{"delta": {"content": "好"}}]}),
            sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "call_1", "type": "function",
                "function": {"name": "open_app", "arguments": '{"app":'},
            }]}}]}),
            sse({"choices": [{"delta": {"tool_calls": [{
                "index": 0, "function": {"arguments": '"notepad"}'},
            }]}}]}),
            b"data: [DONE]\n",
        ]
        chunks = []
        content, calls = ai_client._consume_sse(lines, on_delta=chunks.append)

        self.assertEqual(content, "你好")
        self.assertEqual(chunks, ["你", "好"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["id"], "call_1")
        self.assertEqual(calls[0]["function"]["name"], "open_app")
        self.assertEqual(calls[0]["function"]["arguments"], '{"app":"notepad"}')

    def test_error_payload_raises(self):
        with self.assertRaises(RuntimeError):
            ai_client._consume_sse([sse({"error": {"message": "bad"}})])

    def test_cancel_token_stops_reading(self):
        token = ai_client.CancelToken()
        token.cancel()
        with self.assertRaises(ai_client.RequestCancelled):
            ai_client._consume_sse(
                [sse({"choices": [{"delta": {"content": "x"}}]})],
                cancel_token=token,
            )


class StreamCallTests(unittest.TestCase):
    def _config(self):
        return {"ai": {"api_key": "sk-test", "stream": True, "provider": "deepseek"}}

    @patch("app.net.urlopen")
    def test_sse_response_returns_content_and_calls_on_delta(self, mock_urlopen):
        lines = [
            sse({"choices": [{"delta": {"content": "流"}}]}),
            sse({"choices": [{"delta": {"content": "式"}}]}),
            sse({"choices": [], "usage": {
                "prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
            }}),
            b"data: [DONE]\n",
        ]
        mock_urlopen.return_value = FakeResponse(lines=lines)
        chunks = []
        message = ai_client.call_api_stream(
            self._config(), [{"role": "user", "content": "hi"}], on_delta=chunks.append
        )
        self.assertEqual(message["content"], "流式")
        self.assertEqual(chunks, ["流", "式"])
        self.assertEqual(message["usage"]["prompt_tokens"], 10)
        request = mock_urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["stream_options"], {"include_usage": True})

    @patch("app.net.urlopen")
    def test_json_fallback_when_gateway_ignores_stream(self, mock_urlopen):
        body = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": "普通回答"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8},
        }).encode("utf-8")
        mock_urlopen.return_value = FakeResponse(body=body, content_type="application/json")
        chunks = []
        message = ai_client.call_api_stream(
            self._config(), [{"role": "user", "content": "hi"}], on_delta=chunks.append
        )
        self.assertEqual(message["content"], "普通回答")
        self.assertEqual(chunks, ["普通回答"])
        self.assertEqual(message["usage"]["total_tokens"], 8)


class StreamingWorkerTests(unittest.TestCase):
    @patch("app.ai_client.call_api_stream")
    def test_worker_forwards_stream_deltas(self, mock_stream):
        def fake_stream(config, messages, model_override=None, on_delta=None, cancel_token=None, **_kwargs):
            on_delta("你")
            on_delta("好")
            return {"role": "assistant", "content": "你好"}

        mock_stream.side_effect = fake_stream
        worker = ai_client.ChatWorker(
            {"ai": {"stream": True}, "agent": {"max_model_rounds": 2}},
            [{"role": "user", "content": "hi"}],
        )
        deltas, answers = [], []
        worker.stream_delta.connect(deltas.append)
        worker.finished_ok.connect(answers.append)
        worker.run()

        self.assertEqual(deltas, ["你", "好"])
        self.assertEqual(answers, ["你好"])


if __name__ == "__main__":
    unittest.main()
