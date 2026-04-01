import os
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer
from peft import PeftModel

base_model_path = "/root/lcx/lora/models--Qwen--Qwen2.5-7B-Instruct/snapshots/a09a35458c702b33eeacc393d103063234e8bc28"
lora_path = "/root/lcx/lora/control_lora_model"
save_path = "/root/lcx/lora/merged_model"

os.makedirs(save_path, exist_ok=True)

tokenizer = AutoTokenizer.from_pretrained(lora_path, use_fast=False)

base_model = AutoModelForCausalLM.from_pretrained(
    base_model_path,
    torch_dtype=torch.bfloat16,
)

model = PeftModel.from_pretrained(base_model, lora_path)

merged_model = model.merge_and_unload()
merged_model.save_pretrained(save_path)
tokenizer.save_pretrained(save_path)

print("LoRA 合并完成")
print(f"保存路径: {save_path}")