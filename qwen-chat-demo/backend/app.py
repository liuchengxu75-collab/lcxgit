import os
from typing import List, Literal, Optional

import torch
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from transformers import AutoModelForCausalLM, AutoTokenizer

# ========= 配置 =========
MODEL_PATH = os.environ.get(
    "MODEL_PATH",
    "/root/lcx/lora/models--Qwen--Qwen2.5-7B-Instruct/snapshots/a09a35458c702b33eeacc393d103063234e8bc28"
)

SYSTEM_PROMPT = "你是一个有帮助、准确、简洁的AI助手。"

# ========= FastAPI =========
app = FastAPI(title="Qwen Local Chat API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 本地开发先放开
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ========= 请求体 =========
class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str

class ChatRequest(BaseModel):
    messages: List[Message]
    max_new_tokens: int = 512
    temperature: float = 0.7
    top_p: float = 0.9

class ChatResponse(BaseModel):
    response: str

# ========= 全局模型 =========
tokenizer = None
model = None
device = "cuda" if torch.cuda.is_available() else "cpu"


def resolve_model_path(path: str) -> str:
    """
    如果传入的是 Hugging Face cache 根目录，自动尝试进入 snapshots 下的实际目录。
    """
    snapshots_dir = os.path.join(path, "snapshots")
    if os.path.isdir(snapshots_dir):
        subdirs = [
            os.path.join(snapshots_dir, d)
            for d in os.listdir(snapshots_dir)
            if os.path.isdir(os.path.join(snapshots_dir, d))
        ]
        if subdirs:
            subdirs.sort(key=os.path.getmtime, reverse=True)
            return subdirs[0]
    return path


@app.on_event("startup")
def load_model():
    global tokenizer, model, MODEL_PATH

    real_model_path = resolve_model_path(MODEL_PATH)
    print(f"[INFO] Loading model from: {real_model_path}")
    print(f"[INFO] CUDA available: {torch.cuda.is_available()}")

    tokenizer = AutoTokenizer.from_pretrained(
        real_model_path,
        trust_remote_code=True,
        local_files_only=True
    )

    model_dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32

    model = AutoModelForCausalLM.from_pretrained(
        real_model_path,
        torch_dtype=model_dtype,
        device_map="auto" if torch.cuda.is_available() else None,
        trust_remote_code=True,
        local_files_only=True
    )
    model.eval()

    print("[INFO] Model loaded successfully.")


@app.get("/")
def root():
    return {"message": "Qwen local chat server is running."}


@app.get("/health")
def health():
    return {
        "status": "ok",
        "cuda": torch.cuda.is_available(),
        "device": device,
        "model_path": MODEL_PATH
    }


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    global tokenizer, model

    if tokenizer is None or model is None:
        return ChatResponse(response="模型尚未加载完成。")

    messages = [m.model_dump() for m in req.messages]

    # 如果前端没传 system，就自动补一个
    if not messages or messages[0]["role"] != "system":
        messages = [{"role": "system", "content": SYSTEM_PROMPT}] + messages

    text = tokenizer.apply_chat_template(
        messages,
        tokenize=False,
        add_generation_prompt=True
    )

    model_inputs = tokenizer([text], return_tensors="pt")

    if torch.cuda.is_available():
        model_inputs = {k: v.to(model.device) for k, v in model_inputs.items()}

    with torch.no_grad():
        generated_ids = model.generate(
            **model_inputs,
            max_new_tokens=req.max_new_tokens,
            temperature=req.temperature,
            top_p=req.top_p,
            do_sample=req.temperature > 0,
            pad_token_id=tokenizer.eos_token_id
        )

    input_len = model_inputs["input_ids"].shape[1]
    output_ids = generated_ids[0][input_len:]
    response = tokenizer.decode(output_ids, skip_special_tokens=True).strip()

    return ChatResponse(response=response)