# 控制系统教学助手微调项目说明与使用方法

## 1. 项目简介

本项目用于构建一个面向控制系统课程问答的教学助手，核心目标是验证 LoRA 微调是否能提升模型在教学场景中的回答质量。

完整实验链路分为三步：

1. 训练阶段：使用 LoRA 对基座模型进行监督微调
2. 对比阶段：基座模型 vs 微调模型，做自动指标评测
3. 裁判阶段：调用外部大模型做五维质量打分

对应脚本：

- 训练脚本：/root/lcx/lora/train325.py
- 自动对比脚本：/root/lcx/lora/duibi320.py
- 外部裁判脚本：/root/lcx/lora/judge.py


## 2. 项目目录与关键产物

常用输入：

- 训练集：/root/lcx/lora/data/train.jsonl
- 验证集：/root/lcx/lora/data/val.jsonl
- 测试集：按你实验指定 jsonl 文件

常用输出：

- 训练输出目录：output_run_xxx
	- run_config.json：训练配置快照
	- metrics.json：训练与验证指标
- 对比输出目录：duibi_output_xxx
	- run_config.json：对比配置快照
	- results.jsonl：逐条生成结果
	- metrics_summary.json：自动指标汇总
	- metrics_summary.csv：自动指标表格
- 裁判输出目录：通常与对比目录一致
	- judge_run_config.json：裁判配置快照
	- judge_results.jsonl：逐条裁判结果
	- judge_summary.json：裁判汇总


## 3. 环境准备

建议 Python 3.10+，并确保已安装以下依赖：

- torch
- transformers
- datasets
- trl
- peft
- tqdm
- requests
- rouge-score（可选）
- bert-score（可选）

可参考安装示例：

pip install torch transformers datasets trl peft tqdm requests rouge-score bert-score


## 4. 一键流程（推荐顺序）

先进入项目目录：

cd /root/lcx


### 4.1 训练 LoRA 模型

推荐命令（自动选择精度，固定随机性）：
CUDA_VISIBLE_DEVICES=1
python lora/train325.py --precision auto --seed 42 --deterministic --model_name /root/lcx/lora/models--Qwen--Qwen2.5-7B-Instruct/snapshots/a09a35458c702b33eeacc393d103063234e8bc28 --train_file /root/lcx/lora/data/train.jsonl --val_file /root/lcx/lora/data/val.jsonl --output_dir /root/lcx/output_run_v1 --save_path /root/lcx/lora/control_lora_model_v1

快速试跑 1 轮：

python lora/train325.py --precision auto --seed 42 --deterministic --num_train_epochs 1 --output_dir /root/lcx/output_run_smoke --save_path /root/lcx/lora/control_lora_model_smoke


### 4.2 基座模型 vs 微调模型自动对比

python lora/duibi320.py --test_file /root/lcx/lora/data/val.jsonl --base_model_path /root/lcx/lora/models--Qwen--Qwen2.5-7B-Instruct/snapshots/a09a35458c702b33eeacc393d103063234e8bc28 --ft_model_path /root/lcx/lora/control_lora_model_v1 --ft_type lora --precision auto --seed 42 --deterministic --output_dir /root/lcx/lora/duibi_output_v1 --limit 5

说明：

- 这里使用同一测试集、同一推理参数对两种模型进行公平对比
- 自动生成 results.jsonl 和 metrics_summary.json


### 4.3 外部大模型裁判评测

先设置 API Key（推荐环境变量方式）：

export OPENAI_API_KEY=你的密钥

执行裁判：

python lora/judge.py --results_file /root/lcx/lora/duibi_output_v1/results.jsonl --output_file /root/lcx/lora/duibi_output_v1/judge_results.jsonl --summary_file /root/lcx/lora/duibi_output_v1/judge_summary.json --api_base https://api.moonshot.cn/v1 --judge_model moonshot-v1-8k --seed 42 --deterministic --api_key sk-KKnQvCSFjsyEzBKyRCFxWEHQFldqtXlcgr92o4rMyWbcdAE1 


## 5. 如何解读结果

### 5.1 自动指标

查看文件：metrics_summary.json

重点关注：

- delta_rouge1、delta_rouge2、delta_rougeL
- delta_bertscore_f1（若可用）
- delta_has_method_rate
- delta_has_teaching_points_rate
- delta_has_formula_rate

一般来说，delta 大于 0 代表微调模型在该项优于基座模型。


### 5.2 裁判指标

查看文件：judge_summary.json

重点关注：

- base_win_rate、ft_win_rate、tie_rate
- delta_correctness
- delta_completeness
- delta_professionalism
- delta_clarity
- delta_hallucination_risk

其中 delta_xxx = ft_xxx_avg - base_xxx_avg。


## 6. 可复现配置建议

为了让实验结果可复现，建议固定：

- --seed 42
- --deterministic
- --precision auto（或在固定硬件下统一使用 bf16/fp16）

并保留每次运行生成的：

- run_config.json
- judge_run_config.json


## 7. 常见问题

1) 显存不足（OOM）

- 训练时降低 train_batch_size 或增大 gradient_accumulation_steps
- 推理时减少 max_new_tokens
- 先用 smoke 配置试跑

2) bf16 报不支持

- 改用 --precision auto 或 --precision fp16

3) 裁判接口报错

- 检查 api_base 是否为 OpenAI 兼容接口
- 检查 OPENAI_API_KEY 是否正确
- 增大 timeout，或设置 --max_retries


## 8. 给汇报使用的一句话版本

本项目通过 训练-自动对比-外部裁判 三阶段完成微调效果验证：自动指标衡量文本与结构表现，外部裁判衡量五维质量，最终形成可复现、可追踪、可汇报的实验闭环。
