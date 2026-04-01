import os
import re
import json
import csv
import math
import argparse
import random
from datetime import datetime
from typing import Dict, List, Any

import torch
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer
from peft import PeftModel

# 可选指标
_HAS_ROUGE = True
_HAS_BERTSCORE = True

try:
    from rouge_score import rouge_scorer
except Exception:
    _HAS_ROUGE = False

try:
    from bert_score import score as bertscore_score
except Exception:
    _HAS_BERTSCORE = False


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    data = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            data.append(json.loads(line))
    return data


def save_jsonl(path: str, rows: List[Dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def save_json(path: str, obj: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def set_seed(seed: int, deterministic: bool = True):
    os.environ["PYTHONHASHSEED"] = str(seed)
    random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)

    if torch.cuda.is_available():
        torch.backends.cudnn.deterministic = deterministic
        torch.backends.cudnn.benchmark = not deterministic
    if hasattr(torch, "use_deterministic_algorithms"):
        torch.use_deterministic_algorithms(deterministic, warn_only=True)


def resolve_precision(precision: str):
    if precision == "auto":
        if torch.cuda.is_available() and torch.cuda.is_bf16_supported():
            return "bfloat16", torch.bfloat16
        if torch.cuda.is_available():
            return "float16", torch.float16
        return "float32", torch.float32

    if precision == "bf16":
        if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
            raise ValueError("当前环境不支持 bf16，请改用 --precision auto/fp16/fp32")
        return "bfloat16", torch.bfloat16

    if precision == "fp16":
        if not torch.cuda.is_available():
            raise ValueError("CPU 环境不支持 fp16，请改用 --precision fp32")
        return "float16", torch.float16

    if precision == "fp32":
        return "float32", torch.float32

    raise ValueError(f"未知精度选项: {precision}")


def extract_messages_fields(item: Dict[str, Any]) -> Dict[str, str]:
    """
    从你的训练/测试样本里提取 system/user/reference
    样本格式类似：
    {
      "messages": [
        {"role": "system", "content": "..."},
        {"role": "user", "content": "..."},
        {"role": "assistant", "content": "..."}
      ]
    }
    """
    msgs = item.get("messages", [])
    system_text = ""
    user_text = ""
    assistant_text = ""

    for m in msgs:
        role = m.get("role", "")
        content = m.get("content", "")
        if role == "system":
            system_text = content
        elif role == "user":
            user_text = content
        elif role == "assistant":
            assistant_text = content

    return {
        "system": system_text,
        "user": user_text,
        "reference": assistant_text,
    }


def build_prompt(tokenizer, system_text: str, user_text: str) -> str:
    """
    尽量使用 chat template；如果失败则回退成简单拼接。
    """
    messages = []
    if system_text:
        messages.append({"role": "system", "content": system_text})
    messages.append({"role": "user", "content": user_text})

    if hasattr(tokenizer, "apply_chat_template"):
        try:
            prompt = tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
            )
            return prompt
        except Exception:
            pass

    # fallback
    prompt = ""
    if system_text:
        prompt += f"System:\n{system_text}\n\n"
    prompt += f"User:\n{user_text}\n\nAssistant:\n"
    return prompt


def load_base_model_and_tokenizer(model_path: str, torch_dtype: torch.dtype):

    tokenizer = AutoTokenizer.from_pretrained(model_path, use_fast=False)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    model = AutoModelForCausalLM.from_pretrained(
        model_path,
        torch_dtype=torch_dtype,
        device_map="auto",
    )
    model.eval()
    return model, tokenizer


def load_finetuned_model(
    base_model_path: str,
    ft_model_path: str,
    ft_type: str = "lora",
    torch_dtype: torch.dtype = torch.bfloat16,
):
    """
    ft_type:
      - lora: ft_model_path 是 adapter 路径
      - merged: ft_model_path 是已经 merge 后的完整模型路径
    """
    if ft_type == "merged":
        return load_base_model_and_tokenizer(ft_model_path, torch_dtype=torch_dtype)

    if ft_type != "lora":
        raise ValueError("ft_type 必须是 'lora' 或 'merged'")

    tokenizer = AutoTokenizer.from_pretrained(ft_model_path, use_fast=False)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    base_model = AutoModelForCausalLM.from_pretrained(
        base_model_path,
        torch_dtype=torch_dtype,
        device_map="auto",
    )
    model = PeftModel.from_pretrained(base_model, ft_model_path)
    model.eval()
    return model, tokenizer


@torch.no_grad()
def generate_one(
    model,
    tokenizer,
    system_text: str,
    user_text: str,
    max_new_tokens: int = 512,
    temperature: float = 0.2,
    top_p: float = 0.9,
    do_sample: bool = False,
) -> str:
    prompt = build_prompt(tokenizer, system_text, user_text)
    inputs = tokenizer(prompt, return_tensors="pt").to(model.device)

    gen_kwargs = dict(
        max_new_tokens=max_new_tokens,
        pad_token_id=tokenizer.pad_token_id,
        eos_token_id=tokenizer.eos_token_id,
        do_sample=do_sample,
    )
    if do_sample:
        gen_kwargs["temperature"] = temperature
        gen_kwargs["top_p"] = top_p

    outputs = model.generate(**inputs, **gen_kwargs)
    generated_ids = outputs[0][inputs["input_ids"].shape[1]:]
    text = tokenizer.decode(generated_ids, skip_special_tokens=True).strip()
    return text


def has_method(text: str) -> int:
    patterns = [
        r"\bmethod\b",
        r"##\s*method",
        r"###\s*method",
        r"步骤",
        r"解题思路",
    ]
    text_lower = text.lower()
    return int(any(re.search(p, text_lower) for p in patterns))


def has_teaching_points(text: str) -> int:
    patterns = [
        r"teaching points",
        r"##\s*teaching points",
        r"###\s*teaching points",
        r"教学要点",
        r"教学重点",
    ]
    text_lower = text.lower()
    return int(any(re.search(p, text_lower) for p in patterns))


def has_formula(text: str) -> int:
    # 粗略判断有无公式痕迹
    patterns = [
        r"\\\[",
        r"\\\(",
        r"\$.*?\$",
        r"=",
        r"\\frac",
        r"dot\{",
        r"\bA\s*=",
        r"\bB\s*=",
        r"\bC\s*=",
        r"\bD\s*=",
    ]
    return int(any(re.search(p, text) for p in patterns))


def structure_score(text: str) -> Dict[str, int]:
    return {
        "has_method": has_method(text),
        "has_teaching_points": has_teaching_points(text),
        "has_formula": has_formula(text),
    }


def compute_rouge(preds: List[str], refs: List[str]) -> Dict[str, float]:
    if not _HAS_ROUGE:
        return {}

    scorer = rouge_scorer.RougeScorer(
        ["rouge1", "rouge2", "rougeL"],
        use_stemmer=True
    )

    scores = {"rouge1": [], "rouge2": [], "rougeL": []}
    for pred, ref in zip(preds, refs):
        s = scorer.score(ref, pred)
        scores["rouge1"].append(s["rouge1"].fmeasure)
        scores["rouge2"].append(s["rouge2"].fmeasure)
        scores["rougeL"].append(s["rougeL"].fmeasure)

    return {k: sum(v) / len(v) if v else 0.0 for k, v in scores.items()}


# def compute_bertscore(preds: List[str], refs: List[str], lang: str = "en") -> Dict[str, float]:
#     if not _HAS_BERTSCORE:
#         return {}

#     P, R, F1 = bertscore_score(preds, refs, lang=lang, verbose=False)
#     return {
#         "bertscore_precision": float(P.mean().item()),
#         "bertscore_recall": float(R.mean().item()),
#         "bertscore_f1": float(F1.mean().item()),
#     }
def compute_bertscore(preds: List[str], refs: List[str], lang: str = "en") -> Dict[str, float]:
    if not _HAS_BERTSCORE:
        return {}

    try:
        P, R, F1 = bertscore_score(preds, refs, lang=lang, verbose=False)
        return {
            "bertscore_precision": float(P.mean().item()),
            "bertscore_recall": float(R.mean().item()),
            "bertscore_f1": float(F1.mean().item()),
        }
    except Exception as e:
        print(f"[WARN] BERTScore 计算失败，已跳过: {e}")
        return {}

def compute_average_structure(rows: List[Dict[str, Any]], key_prefix: str) -> Dict[str, float]:
    keys = ["has_method", "has_teaching_points", "has_formula"]
    out = {}
    n = len(rows) if rows else 1

    for k in keys:
        out[f"{key_prefix}_{k}_rate"] = sum(r[f"{key_prefix}_{k}"] for r in rows) / n
    return out


def write_summary_csv(path: str, summary: Dict[str, Any]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["metric", "value"])
        for k, v in summary.items():
            writer.writerow([k, v])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test_file", type=str, required=True, help="测试集 jsonl 路径")
    parser.add_argument("--base_model_path", type=str, required=True, help="基座模型路径")
    parser.add_argument("--ft_model_path", type=str, required=True, help="LoRA 或 merged 模型路径")
    parser.add_argument("--ft_type", type=str, default="lora", choices=["lora", "merged"], help="微调模型类型")
    parser.add_argument("--output_dir", type=str, default="./duibi_output")
    parser.add_argument(
        "--precision",
        type=str,
        default="auto",
        choices=["auto", "fp16", "bf16", "fp32"],
        help="推理精度：auto/bf16/fp16/fp32",
    )
    parser.add_argument(
        "--dtype",
        type=str,
        default=None,
        choices=["float16", "bfloat16", "float32"],
        help="兼容旧参数，优先级低于 --precision",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--deterministic",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="是否启用确定性设置（默认开启）",
    )
    parser.add_argument("--max_new_tokens", type=int, default=512)
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--top_p", type=float, default=0.9)
    parser.add_argument("--do_sample", action="store_true")
    parser.add_argument("--limit", type=int, default=-1, help="只评测前 N 条，-1 表示全部")
    parser.add_argument("--lang", type=str, default="en", help="BERTScore 语言，英文用 en")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)
    set_seed(args.seed, deterministic=args.deterministic)

    # 兼容旧参数：如果传入 --dtype，则映射为对应 precision。
    if args.dtype is not None:
        dtype_to_precision = {
            "float16": "fp16",
            "bfloat16": "bf16",
            "float32": "fp32",
        }
        args.precision = dtype_to_precision[args.dtype]

    resolved_dtype_name, torch_dtype = resolve_precision(args.precision)

    run_config = vars(args).copy()
    run_config["resolved_dtype"] = resolved_dtype_name
    run_config["start_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_json(os.path.join(args.output_dir, "run_config.json"), run_config)

    print("加载测试集...")
    raw_data = load_jsonl(args.test_file)
    if args.limit > 0:
        raw_data = raw_data[:args.limit]

    print("加载基座模型...")
    base_model, base_tokenizer = load_base_model_and_tokenizer(
        args.base_model_path,
        torch_dtype=torch_dtype,
    )

    print("加载微调模型...")
    ft_model, ft_tokenizer = load_finetuned_model(
        base_model_path=args.base_model_path,
        ft_model_path=args.ft_model_path,
        ft_type=args.ft_type,
        torch_dtype=torch_dtype,
    )

    results = []
    refs = []
    base_preds = []
    ft_preds = []

    print("开始生成并对比...")
    for idx, item in enumerate(tqdm(raw_data)):
        fields = extract_messages_fields(item)
        system_text = fields["system"]
        user_text = fields["user"]
        reference = fields["reference"]

        base_output = generate_one(
            model=base_model,
            tokenizer=base_tokenizer,
            system_text=system_text,
            user_text=user_text,
            max_new_tokens=args.max_new_tokens,
            temperature=args.temperature,
            top_p=args.top_p,
            do_sample=args.do_sample,
        )

        ft_output = generate_one(
            model=ft_model,
            tokenizer=ft_tokenizer,
            system_text=system_text,
            user_text=user_text,
            max_new_tokens=args.max_new_tokens,
            temperature=args.temperature,
            top_p=args.top_p,
            do_sample=args.do_sample,
        )

        base_struct = structure_score(base_output)
        ft_struct = structure_score(ft_output)

        row = {
            "id": idx,
            "system": system_text,
            "user": user_text,
            "reference": reference,
            "base_output": base_output,
            "ft_output": ft_output,
            "base_has_method": base_struct["has_method"],
            "base_has_teaching_points": base_struct["has_teaching_points"],
            "base_has_formula": base_struct["has_formula"],
            "ft_has_method": ft_struct["has_method"],
            "ft_has_teaching_points": ft_struct["has_teaching_points"],
            "ft_has_formula": ft_struct["has_formula"],
        }
        results.append(row)

        refs.append(reference)
        base_preds.append(base_output)
        ft_preds.append(ft_output)

    results_path = os.path.join(args.output_dir, "results.jsonl")
    save_jsonl(results_path, results)

    print("计算指标...")
    summary = {
        "num_samples": len(results),
        "rouge_available": _HAS_ROUGE,
        "bertscore_available": _HAS_BERTSCORE,
    }

    # base metrics
    base_rouge = compute_rouge(base_preds, refs)
    base_bert = compute_bertscore(base_preds, refs, lang=args.lang)
    base_struct = compute_average_structure(results, "base")

    # ft metrics
    ft_rouge = compute_rouge(ft_preds, refs)
    ft_bert = compute_bertscore(ft_preds, refs, lang=args.lang)
    ft_struct = compute_average_structure(results, "ft")

    for k, v in base_rouge.items():
        summary[f"base_{k}"] = v
    for k, v in base_bert.items():
        summary[f"base_{k}"] = v
    for k, v in base_struct.items():
        summary[k] = v

    for k, v in ft_rouge.items():
        summary[f"ft_{k}"] = v
    for k, v in ft_bert.items():
        summary[f"ft_{k}"] = v
    for k, v in ft_struct.items():
        summary[k] = v

    # 差值
    for metric in ["rouge1", "rouge2", "rougeL", "bertscore_f1"]:
        bk = f"base_{metric}"
        fk = f"ft_{metric}"
        if bk in summary and fk in summary:
            summary[f"delta_{metric}"] = summary[fk] - summary[bk]

    for metric in ["has_method_rate", "has_teaching_points_rate", "has_formula_rate"]:
        bk = f"base_{metric}"
        fk = f"ft_{metric}"
        if bk in summary and fk in summary:
            summary[f"delta_{metric}"] = summary[fk] - summary[bk]

    summary_json_path = os.path.join(args.output_dir, "metrics_summary.json")
    with open(summary_json_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    summary_csv_path = os.path.join(args.output_dir, "metrics_summary.csv")
    write_summary_csv(summary_csv_path, summary)

    print("\n评测完成。")
    print(f"详细结果: {results_path}")
    print(f"指标汇总(JSON): {summary_json_path}")
    print(f"指标汇总(CSV):  {summary_csv_path}")

    print("\n关键结果预览：")
    preview_keys = [
        "num_samples",
        "base_rougeL", "ft_rougeL", "delta_rougeL",
        "base_bertscore_f1", "ft_bertscore_f1", "delta_bertscore_f1",
        "base_has_method_rate", "ft_has_method_rate", "delta_has_method_rate",
        "base_has_teaching_points_rate", "ft_has_teaching_points_rate", "delta_has_teaching_points_rate",
        "base_has_formula_rate", "ft_has_formula_rate", "delta_has_formula_rate",
    ]
    for k in preview_keys:
        if k in summary:
            print(f"{k}: {summary[k]}")


if __name__ == "__main__":
    main()