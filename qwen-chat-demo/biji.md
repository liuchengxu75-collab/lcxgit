export MODEL_PATH=/root/lcx/lora/models--Qwen--Qwen2.5-7B-Instruct
uvicorn app:app --host 0.0.0.0 --port 8000

另一个终端
cd /root/lcx/qwen-chat-demo/frontend
python3 -m http.server 8080 --bind 0.0.0.0

##
在服务器终端 1 启动后端
cd /root/lcx/qwen-chat-demo/backend
source .venv/bin/activate
export MODEL_PATH=/root/lcx/lora/models--Qwen--Qwen2.5-7B-Instruct/snapshots/a09a35458c702b33eeacc393d103063234e8bc28
uvicorn app:app --host 0.0.0.0 --port 8000
在服务器终端 2 启动前端
cd /root/lcx/qwen-chat-demo/frontend
python3 -m http.server 8080 --bind 0.0.0.0
在 VS Code 转发两个端口
8000
8080
在你本地浏览器打开
http://127.0.0.1:8080