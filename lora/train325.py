import os
import json
import random
import argparse
from datetime import datetime

import numpy as np
import torch
from datasets import load_dataset
from transformers import AutoModelForCausalLM, AutoTokenizer
from peft import LoraConfig
from trl import SFTTrainer, SFTConfig


def parse_args():
    parser = argparse.ArgumentParser(description="LoRA SFT training for control-system assistant")

    # 路径参数
    parser.add_argument("--model_name", type=str, default="/root/models/Qwen2.5-7B-Instruct")
    parser.add_argument("--train_file", type=str, default="/root/lcx/lora/data/train.jsonl")
    parser.add_argument("--val_file", type=str, default="/root/lcx/lora/data/val.jsonl")
    parser.add_argument("--output_dir", type=str, default="./output_run")
    parser.add_argument("--save_path", type=str, default="/root/lcx/lora/control_lora_model")

    # 训练参数
    parser.add_argument("--num_train_epochs", type=int, default=5)
    parser.add_argument("--train_batch_size", type=int, default=1)
    parser.add_argument("--eval_batch_size", type=int, default=1)
    parser.add_argument("--gradient_accumulation_steps", type=int, default=8)
    parser.add_argument("--learning_rate", type=float, default=5e-5)
    parser.add_argument("--warmup_ratio", type=float, default=0.03)
    parser.add_argument("--weight_decay", type=float, default=0.01)
    parser.add_argument("--logging_steps", type=int, default=5)
    parser.add_argument("--save_total_limit", type=int, default=2)
    parser.add_argument("--max_length", type=int, default=1536)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--precision",
        type=str,
        default="auto",
        choices=["auto", "fp16", "bf16", "fp32"],
        help="训练精度：auto/bf16/fp16/fp32",
    )
    parser.add_argument(
        "--deterministic",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="是否启用确定性训练设置（默认开启）",
    )

    # LoRA 参数
    parser.add_argument("--lora_r", type=int, default=16)
    parser.add_argument("--lora_alpha", type=int, default=32)
    parser.add_argument("--lora_dropout", type=float, default=0.05)
    parser.add_argument(
        "--target_modules",
        type=str,
        nargs="+",
        default=["q_proj", "v_proj"],
        help='例如: --target_modules q_proj v_proj 或 --target_modules q_proj k_proj v_proj o_proj'
    )

    return parser.parse_args()


def set_seed(seed: int, deterministic: bool = True):
    os.environ["PYTHONHASHSEED"] = str(seed)
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)

    # 固定 cuDNN 和算子确定性，提升复现性。
    if torch.cuda.is_available():
        torch.backends.cudnn.deterministic = deterministic
        torch.backends.cudnn.benchmark = not deterministic
    if hasattr(torch, "use_deterministic_algorithms"):
        torch.use_deterministic_algorithms(deterministic, warn_only=True)


def resolve_precision(precision: str):
    """
    自动选择训练精度：
    - CUDA + 支持 bf16 -> bf16
    - CUDA + 不支持 bf16 -> fp16
    - 无 CUDA -> fp32
    """
    if precision == "auto":
        if torch.cuda.is_available():
            if torch.cuda.is_bf16_supported():
                return torch.bfloat16, True, False
            return torch.float16, False, True
        return torch.float32, False, False

    if precision == "bf16":
        if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
            raise ValueError("当前环境不支持 bf16，请改用 --precision auto/fp16/fp32")
        return torch.bfloat16, True, False

    if precision == "fp16":
        if not torch.cuda.is_available():
            raise ValueError("CPU 环境不支持 fp16，请改用 --precision fp32")
        return torch.float16, False, True

    if precision == "fp32":
        return torch.float32, False, False

    raise ValueError(f"未知精度选项: {precision}")


def safe_apply_chat_template(tokenizer, messages):
    """
    优先走 tokenizer.apply_chat_template；
    如果 tokenizer 不支持，再退回手工拼接。
    """
    if hasattr(tokenizer, "apply_chat_template"):
        return tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=False
        )

    parts = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        parts.append(f"{role}: {content}")
    return "\n".join(parts)


def normalize_conversations(conv_list):
    """
    兼容类似 ShareGPT 风格:
    [{"from": "human", "value": "..."},
     {"from": "gpt", "value": "..."}]
    转成:
    [{"role": "user", "content": "..."},
     {"role": "assistant", "content": "..."}]
    """
    role_map = {
        "human": "user",
        "user": "user",
        "gpt": "assistant",
        "assistant": "assistant",
        "system": "system",
    }

    messages = []
    for item in conv_list:
        raw_role = item.get("from", item.get("role", "user"))
        role = role_map.get(raw_role, raw_role)
        content = item.get("value", item.get("content", ""))
        messages.append({"role": role, "content": content})
    return messages


def example_to_text(example, tokenizer):
    """
    显式定义“样本如何转成训练文本”。
    优先支持以下几类数据格式：
    1) messages: [{"role": "...", "content": "..."}]
    2) conversations: [{"from": "...", "value": "..."}]
    3) instruction/input/output
    4) prompt/response
    5) question/answer
    """

    # 1) 标准 messages 格式
    if "messages" in example and example["messages"]:
        return safe_apply_chat_template(tokenizer, example["messages"])

    # 2) conversations / ShareGPT 风格
    if "conversations" in example and example["conversations"]:
        messages = normalize_conversations(example["conversations"])
        return safe_apply_chat_template(tokenizer, messages)

    # 3) instruction/input/output 风格
    instruction = example.get("instruction", "")
    input_text = example.get("input", "")
    output_text = example.get("output", "")

    # 4) prompt/response 风格
    if not instruction and not output_text:
        instruction = example.get("prompt", "")
        output_text = example.get("response", "")

    # 5) question/answer 风格
    if not instruction and not output_text:
        instruction = example.get("question", "")
        output_text = example.get("answer", "")

    system_text = example.get(
        "system",
        "你是控制系统课程助教。回答时要概念清晰、步骤完整、公式准确，并兼顾教学性。"
    )

    user_text = instruction.strip()
    if input_text:
        if user_text:
            user_text += f"\n\n补充信息：\n{input_text.strip()}"
        else:
            user_text = input_text.strip()

    messages = [
        {"role": "system", "content": system_text},
        {"role": "user", "content": user_text},
        {"role": "assistant", "content": output_text},
    ]
    return safe_apply_chat_template(tokenizer, messages)


def preview_dataset(dataset, tokenizer, split_name="train", num_samples=2):
    print(f"\n========== 数据集预览: {split_name} ==========")
    print(f"样本数: {len(dataset)}")
    if len(dataset) == 0:
        raise ValueError(f"{split_name} 数据集为空，请检查文件内容。")

    for i in range(min(num_samples, len(dataset))):
        ex = dataset[i]
        print(f"\n--- 原始样本 {i} ---")
        print(json.dumps(ex, ensure_ascii=False, indent=2)[:1200])

        text = example_to_text(ex, tokenizer)
        token_ids = tokenizer(text, truncation=False)["input_ids"]

        print(f"\n--- 格式化后文本 {i} ---")
        print(text[:1200])
        print(f"\ntoken 长度: {len(token_ids)}")


def save_json(obj, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def main():
    args = parse_args()
    os.makedirs(args.output_dir, exist_ok=True)
    os.makedirs(args.save_path, exist_ok=True)

    set_seed(args.seed, deterministic=args.deterministic)
    dtype, use_bf16, use_fp16 = resolve_precision(args.precision)

    print("========== 训练配置 ==========")
    print(f"model_name: {args.model_name}")
    print(f"train_file: {args.train_file}")
    print(f"val_file:   {args.val_file}")
    print(f"output_dir: {args.output_dir}")
    print(f"save_path:  {args.save_path}")
    print(f"precision:  {args.precision}")
    print(f"dtype:      {dtype}")
    print(f"bf16:       {use_bf16}")
    print(f"fp16:       {use_fp16}")
    print(f"seed:       {args.seed}")
    print(f"deterministic: {args.deterministic}")

    # 保存一份实验配置，方便复现
    run_config = vars(args).copy()
    run_config["resolved_dtype"] = str(dtype)
    run_config["resolved_bf16"] = use_bf16
    run_config["resolved_fp16"] = use_fp16
    run_config["start_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_json(run_config, os.path.join(args.output_dir, "run_config.json"))

    # 1. 加载数据集
    dataset = load_dataset(
        "json",
        data_files={
            "train": args.train_file,
            "validation": args.val_file
        }
    )

    # 2. 加载 tokenizer
    tokenizer = AutoTokenizer.from_pretrained(args.model_name, use_fast=False)

    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"

    # 3. 训练前先检查数据
    preview_dataset(dataset["train"], tokenizer, split_name="train", num_samples=2)
    preview_dataset(dataset["validation"], tokenizer, split_name="validation", num_samples=1)

    # 4. 加载模型

    # model = AutoModelForCausalLM.from_pretrained(
    #     args.model_name,
    #     torch_dtype=dtype,
    # )
    model = AutoModelForCausalLM.from_pretrained(
        args.model_name,
        torch_dtype=dtype,
    )

    model.config.use_cache = False
    model.config.pad_token_id = tokenizer.pad_token_id

    if hasattr(model, "gradient_checkpointing_enable"):
        model.gradient_checkpointing_enable()

    # 某些环境下配合 gradient checkpointing 更稳
    if hasattr(model, "enable_input_require_grads"):
        model.enable_input_require_grads()

    # 5. 配置 LoRA
    peft_config = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=args.lora_dropout,
        target_modules=args.target_modules,
        bias="none",
        task_type="CAUSAL_LM",
    )

    # 6. 配置 SFT
    sft_config = SFTConfig(
        output_dir=args.output_dir,
        num_train_epochs=args.num_train_epochs,
        per_device_train_batch_size=args.train_batch_size,
        per_device_eval_batch_size=args.eval_batch_size,
        gradient_accumulation_steps=args.gradient_accumulation_steps,
        learning_rate=args.learning_rate,
        warmup_ratio=args.warmup_ratio,
        weight_decay=args.weight_decay,
        logging_steps=args.logging_steps,
        save_strategy="epoch",
        eval_strategy="epoch",
        load_best_model_at_end=True,
        metric_for_best_model="eval_loss",
        greater_is_better=False,
        save_total_limit=args.save_total_limit,
        report_to="none",
        bf16=use_bf16,
        fp16=use_fp16,
        max_length=args.max_length,
        packing=False,
        seed=args.seed,
        remove_unused_columns=False,
        lr_scheduler_type="cosine",
    )

    # 7. 构建 Trainer
    trainer = SFTTrainer(
        model=model,
        args=sft_config,
        train_dataset=dataset["train"],
        eval_dataset=dataset["validation"],
        processing_class=tokenizer,
        peft_config=peft_config,
        formatting_func=lambda ex: example_to_text(ex, tokenizer),
    )

    # 打印可训练参数量
    if hasattr(trainer.model, "print_trainable_parameters"):
        print("\n========== 可训练参数 ==========")
        trainer.model.print_trainable_parameters()

    # 8. 开始训练
    print("\n========== 开始训练 ==========")
    train_result = trainer.train()

    # 9. 保存训练状态和指标
    trainer.save_state()

    metrics = {"train_metrics": train_result.metrics}
    try:
        eval_metrics = trainer.evaluate()
        metrics["eval_metrics"] = eval_metrics
    except Exception as e:
        metrics["eval_metrics_error"] = str(e)

    save_json(metrics, os.path.join(args.output_dir, "metrics.json"))

    # 10. 保存 LoRA adapter 和 tokenizer
    trainer.model.save_pretrained(args.save_path)
    tokenizer.save_pretrained(args.save_path)

    print(f"\n训练完成，LoRA 模型已保存到: {args.save_path}")
    print(f"训练日志与配置已保存到: {args.output_dir}")


if __name__ == "__main__":
    main()