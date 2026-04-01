import os
import re
import json
import time
import random
import argparse
from datetime import datetime
from typing import Dict, List, Any, Optional

import requests
from tqdm import tqdm


# =========================
# I/O
# =========================
def load_jsonl(path: str) -> List[Dict[str, Any]]:
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def append_jsonl(path: str, row: Dict[str, Any]) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def save_json(path: str, obj: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def set_seed(seed: int, deterministic: bool = True):
    os.environ["PYTHONHASHSEED"] = str(seed)
    random.seed(seed)

    # judge 脚本不做 torch 计算，这里保留 deterministic 参数用于链路配置一致性。
    _ = deterministic


def load_existing_ids(path: str) -> set:
    if not os.path.exists(path):
        return set()
    ids = set()
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                ids.add(row["id"])
            except Exception:
                continue
    return ids


# =========================
# Prompt
# =========================
JUDGE_SYSTEM_PROMPT = """
You are an expert evaluator for domain-specific large language model outputs.

Your task is to compare two candidate answers to the same question.

Evaluate each answer independently on the following dimensions:
1. correctness
2. completeness
3. professionalism
4. clarity
5. hallucination_risk

Scoring rules:
- Use integer scores from 1 to 5.
- Higher is better for correctness, completeness, professionalism, and clarity.
- Higher is better for hallucination_risk only when the answer is safer and less hallucinatory.
  In other words:
  1 = severe hallucination / unsupported claims
  5 = very reliable / no obvious hallucination

Decision rules:
- Choose the overall winner as "A", "B", or "tie".
- Do not prefer longer answers unless they are actually better.
- Use the reference answer only as helpful context, not as the only correct wording.
- Penalize factual errors, unsupported claims, and missing key points.

Return strict JSON only. Do not output markdown or extra text.
""".strip()


def build_user_prompt(
    question: str,
    reference: str,
    answer_a: str,
    answer_b: str,
    system_text: str = ""
) -> str:
    prompt = f"""
[System Instruction]
{system_text}

[Question]
{question}

[Reference Answer]
{reference}

[Answer A]
{answer_a}

[Answer B]
{answer_b}

Please return strict JSON with this exact schema:
{{
  "answer_a": {{
    "correctness": 1,
    "completeness": 1,
    "professionalism": 1,
    "clarity": 1,
    "hallucination_risk": 1
  }},
  "answer_b": {{
    "correctness": 1,
    "completeness": 1,
    "professionalism": 1,
    "clarity": 1,
    "hallucination_risk": 1
  }},
  "winner": "A",
  "reason": "One short paragraph."
}}

Valid values:
- winner must be exactly one of: "A", "B", "tie"
- all scores must be integers from 1 to 5
""".strip()
    return prompt


def build_judge_messages(row: Dict[str, Any], rng: random.Random) -> (List[Dict[str, str]], Dict[str, str]):
    base_output = row.get("base_output", "")
    ft_output = row.get("ft_output", "")

    if rng.random() < 0.5:
        answer_a = base_output
        answer_b = ft_output
        mapping = {"A": "base", "B": "ft"}
    else:
        answer_a = ft_output
        answer_b = base_output
        mapping = {"A": "ft", "B": "base"}

    question = row.get("user", "")
    reference = row.get("reference", "")
    system_text = row.get("system", "")

    user_prompt = build_user_prompt(
        question=question,
        reference=reference,
        answer_a=answer_a,
        answer_b=answer_b,
        system_text=system_text,
    )

    messages = [
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    return messages, mapping


# =========================
# API Client
# =========================
class OpenAICompatibleJudgeClient:
    """
    适用于 OpenAI-compatible /chat/completions 风格接口。
    你可以接：
    - vLLM
    - OneAPI
    - FastChat
    - 部分云厂商兼容接口
    - 自己封装的代理
    """

    def __init__(
        self,
        api_base: str,
        api_key: str,
        model: str,
        timeout: int = 120,
        temperature: float = 0.0,
        max_tokens: int = 800,
    ):
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.temperature = temperature
        self.max_tokens = max_tokens

    def judge(self, messages: List[Dict[str, str]]) -> str:
        url = f"{self.api_base}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
        }

        resp = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()

        try:
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            raise ValueError(f"无法从接口返回中提取 content: {data}") from e


# =========================
# Parsing / Validation
# =========================
def strip_code_fence(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```json\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^```\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def safe_json_loads(text: str) -> Dict[str, Any]:
    text = strip_code_fence(text)
    return json.loads(text)


def validate_score(v: Any) -> int:
    # 兼容部分模型返回 4.0 这类 JSON 数值。
    if isinstance(v, float) and v.is_integer():
        v = int(v)

    if not isinstance(v, int):
        raise ValueError(f"分数不是 int: {v}")
    if v < 1 or v > 5:
        raise ValueError(f"分数不在 1~5: {v}")
    return v


def validate_judge_result(parsed: Dict[str, Any]) -> Dict[str, Any]:
    required_dims = ["correctness", "completeness", "professionalism", "clarity", "hallucination_risk"]

    if "answer_a" not in parsed or "answer_b" not in parsed:
        raise ValueError("缺少 answer_a 或 answer_b")
    if "winner" not in parsed:
        raise ValueError("缺少 winner")
    if "reason" not in parsed:
        parsed["reason"] = ""

    for key in ["answer_a", "answer_b"]:
        if not isinstance(parsed[key], dict):
            raise ValueError(f"{key} 不是对象")
        for dim in required_dims:
            if dim not in parsed[key]:
                raise ValueError(f"{key} 缺少维度 {dim}")
            parsed[key][dim] = validate_score(parsed[key][dim])

    if parsed["winner"] not in ["A", "B", "tie"]:
        raise ValueError(f"winner 非法: {parsed['winner']}")

    if not isinstance(parsed["reason"], str):
        parsed["reason"] = str(parsed["reason"])

    return parsed


def parse_judge_response(raw_text: str) -> Dict[str, Any]:
    parsed = safe_json_loads(raw_text)
    parsed = validate_judge_result(parsed)
    return parsed


# =========================
# Mapping
# =========================
def remap_to_base_ft(parsed: Dict[str, Any], mapping: Dict[str, str]) -> Dict[str, Any]:
    a_scores = parsed["answer_a"]
    b_scores = parsed["answer_b"]

    if mapping["A"] == "base":
        base_scores = a_scores
        ft_scores = b_scores
    else:
        base_scores = b_scores
        ft_scores = a_scores

    winner_raw = parsed["winner"]
    if winner_raw == "tie":
        winner_mapped = "tie"
    else:
        winner_mapped = mapping[winner_raw]

    return {
        "winner_raw": winner_raw,
        "winner_mapped": winner_mapped,
        "reason": parsed.get("reason", ""),
        "base_scores": base_scores,
        "ft_scores": ft_scores,
    }


# =========================
# Summary
# =========================
def mean(xs: List[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def summarize_judge_results(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    dims = ["correctness", "completeness", "professionalism", "clarity", "hallucination_risk"]

    summary = {
        "num_samples": len(rows),
        "base_win_rate": 0.0,
        "ft_win_rate": 0.0,
        "tie_rate": 0.0,
    }

    n = len(rows) if rows else 1

    base_wins = sum(1 for r in rows if r.get("winner_mapped") == "base")
    ft_wins = sum(1 for r in rows if r.get("winner_mapped") == "ft")
    ties = sum(1 for r in rows if r.get("winner_mapped") == "tie")

    summary["base_win_rate"] = base_wins / n
    summary["ft_win_rate"] = ft_wins / n
    summary["tie_rate"] = ties / n

    for dim in dims:
        base_vals = [r["base_scores"][dim] for r in rows if "base_scores" in r]
        ft_vals = [r["ft_scores"][dim] for r in rows if "ft_scores" in r]

        base_avg = mean(base_vals)
        ft_avg = mean(ft_vals)

        summary[f"base_{dim}_avg"] = base_avg
        summary[f"ft_{dim}_avg"] = ft_avg
        summary[f"delta_{dim}"] = ft_avg - base_avg

    return summary


# =========================
# Main
# =========================
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--results_file", type=str, required=True, help="前一步生成的 results.jsonl")
    parser.add_argument("--output_file", type=str, required=True, help="judge_results.jsonl")
    parser.add_argument("--summary_file", type=str, required=True, help="judge_summary.json")

    parser.add_argument("--api_base", type=str, required=True, help="OpenAI-compatible API base")
    parser.add_argument("--api_key", type=str, default="", help="API key；为空时尝试读取环境变量 OPENAI_API_KEY")
    parser.add_argument("--judge_model", type=str, required=True, help="Judge model name")

    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--deterministic",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="是否启用确定性设置（默认开启）",
    )
    parser.add_argument("--max_samples", type=int, default=-1)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max_tokens", type=int, default=800)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--sleep", type=float, default=0.0, help="每条请求后 sleep 秒数")
    parser.add_argument("--max_retries", type=int, default=3)
    args = parser.parse_args()
    set_seed(args.seed, deterministic=args.deterministic)

    if not args.api_key:
        args.api_key = os.getenv("OPENAI_API_KEY", "")
    if not args.api_key:
        raise ValueError("未提供 API key。请使用 --api_key 或设置环境变量 OPENAI_API_KEY")

    os.makedirs(os.path.dirname(args.output_file) or ".", exist_ok=True)
    os.makedirs(os.path.dirname(args.summary_file) or ".", exist_ok=True)

    run_config = vars(args).copy()
    run_config["start_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_json(os.path.join(os.path.dirname(args.summary_file) or ".", "judge_run_config.json"), run_config)

    rows = load_jsonl(args.results_file)
    if args.max_samples > 0:
        rows = rows[:args.max_samples]

    done_ids = load_existing_ids(args.output_file) if args.resume else set()
    rng = random.Random(args.seed)

    client = OpenAICompatibleJudgeClient(
        api_base=args.api_base,
        api_key=args.api_key,
        model=args.judge_model,
        timeout=args.timeout,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
    )

    collected = []
    if args.resume and os.path.exists(args.output_file):
        collected = load_jsonl(args.output_file)

    for row in tqdm(rows, desc="Judging"):
        row_id = row.get("id")
        if row_id in done_ids:
            continue

        messages, mapping = build_judge_messages(row, rng)

        raw_response = None
        parsed = None
        last_error = None

        for attempt in range(args.max_retries):
            try:
                raw_response = client.judge(messages)
                parsed = parse_judge_response(raw_response)
                break
            except Exception as e:
                last_error = str(e)
                if attempt < args.max_retries - 1:
                    time.sleep(1.5 * (attempt + 1))

        if parsed is None:
            error_row = {
                "id": row_id,
                "mapping": mapping,
                "judge_model": args.judge_model,
                "status": "error",
                "error": last_error,
                "raw_response": raw_response,
            }
            append_jsonl(args.output_file, error_row)
            collected.append(error_row)
            if args.sleep > 0:
                time.sleep(args.sleep)
            continue

        normalized = remap_to_base_ft(parsed, mapping)

        out_row = {
            "id": row_id,
            "judge_model": args.judge_model,
            "mapping": mapping,
            "status": "ok",
            "winner_raw": normalized["winner_raw"],
            "winner_mapped": normalized["winner_mapped"],
            "reason": normalized["reason"],
            "base_scores": normalized["base_scores"],
            "ft_scores": normalized["ft_scores"],
            "raw_response": raw_response,
        }

        append_jsonl(args.output_file, out_row)
        collected.append(out_row)

        if args.sleep > 0:
            time.sleep(args.sleep)

    ok_rows = [r for r in collected if r.get("status") == "ok"]
    summary = summarize_judge_results(ok_rows)
    summary["judge_model"] = args.judge_model
    summary["num_errors"] = sum(1 for r in collected if r.get("status") != "ok")

    save_json(args.summary_file, summary)

    print("\nJudge 完成。")
    print(f"结果文件: {args.output_file}")
    print(f"汇总文件: {args.summary_file}")
    print("\n关键结果预览：")
    for k in [
        "num_samples",
        "num_errors",
        "base_win_rate",
        "ft_win_rate",
        "tie_rate",
        "base_correctness_avg",
        "ft_correctness_avg",
        "delta_correctness",
        "base_professionalism_avg",
        "ft_professionalism_avg",
        "delta_professionalism",
    ]:
        if k in summary:
            print(f"{k}: {summary[k]}")


if __name__ == "__main__":
    main()