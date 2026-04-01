# 对比实验的代码duibi320.py
python /root/lcx/lora/duibi320.py --test_file /root/lcx/lora/data/val.jsonl --base_model_path /root/lcx/lora/models--Qwen--Qwen2.5-7B-Instruct/snapshots/a09a35458c702b33eeacc393d103063234e8bc28 --ft_model_path /root/lcx/lora/control_lora_model_v3 --ft_type lora --output_dir /root/lcx/lora/duibi_output_test --max_new_tokens 768 --limit 5





# train325
CUDA_VISIBLE_DEVICES=0 PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True python /root/lcx/lora/train325.py   --model_name /root/lcx/lora/models--Qwen--Qwen2.5-7B-Instruct/snapshots/a09a35458c702b33eeacc393d103063234e8bc28   --train_file /root/lcx/lora/data/train.jsonl   --val_file /root/lcx/lora/data/val.jsonl   --output_dir ./output_run_v3   --save_path /root/lcx/lora/control_lora_model_v3   --max_length 1024


# judge.py
python /root/lcx/lora/judge.py \
  --results_file /root/lcx/lora/duibi_output_test/results.jsonl \
  --output_file /root/lcx/lora/duibi_output_test/judge_results.jsonl \
  --summary_file /root/lcx/lora/duibi_output_test/judge_summary.json \
  --api_base https://api.moonshot.cn/v1 \
  --api_key sk-KKnQvCSFjsyEzBKyRCFxWEHQFldqtXlcgr92o4rMyWbcdAE1 \
  --judge_model kimi-k2.5 \
  --temperature 1 \
  --resume
#温度应该是0

#
下次你自己跑，直接按这个顺序复制执行就行。
先进入目录并设置 Kimi 参数：
cd /root/lcx/lora
export KIMI_API_BASE="https://api.moonshot.cn/v1"
export KIMI_API_KEY="你的KimiKey"
export KIMI_MODEL="moonshot-v1-8k"
先小样本联调（10条）：
python judge.py
--results_file results.jsonl
--output_file judge_results.jsonl
--summary_file judge_summary.json
--api_base "$KIMI_API_BASE"
--api_key "$KIMI_API_KEY"
--judge_model "$KIMI_MODEL"
--max_samples 10
--temperature 0
--max_retries 3
--sleep 0.2
正式全量跑（去掉 max_samples）：
python judge.py
--results_file /root/lcx/lora/duibi_output_test/results.jsonl
--output_file /root/lcx/lora/duibi_output_test/judge_results.jsonl
--summary_file /root/lcx/lora/duibi_output_test/judge_summary.json
--api_base "$KIMI_API_BASE"
--api_key "$KIMI_API_KEY"
--judge_model "$KIMI_MODEL"
--temperature 0
--max_retries 3
--sleep 0.2
如果中断后续跑：
在上面命令最后加 --resume 即可。
