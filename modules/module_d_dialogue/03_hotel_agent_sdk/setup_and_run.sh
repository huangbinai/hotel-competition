#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

MODEL_NAME="sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
MODEL_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/${MODEL_NAME}.tar.bz2"

if [ ! -f ".env" ]; then
  echo "[ERROR] 未找到 .env 文件！请先执行: cp .env.example .env 并填入真实密钥。"
  exit 1
fi

if grep -q "PLEASE_FILL_" ".env"; then
  echo "[ERROR] .env 中仍包含 PLEASE_FILL_ 占位符，请先填入真实 AppSecret 与 LLM API Key。"
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "[1/4] 创建 Python 虚拟环境 .venv ..."
  python3 -m venv .venv
fi

echo "[2/4] 安装离线 linksoul-agentsdk 与 Python 依赖 ..."
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install wheels/linksoul_agentsdk-1.4.0a0-py3-none-any.whl -q
.venv/bin/pip install -r requirements.txt -q

if [ ! -f "models/${MODEL_NAME}/model.int8.onnx" ]; then
  echo "[3/4] 下载 SenseVoiceSmall-int8 多语言语音模型（约 155MB）..."
  mkdir -p models
  curl -fSL --retry 3 -o "models/${MODEL_NAME}.tar.bz2" "${MODEL_URL}"
  tar xjf "models/${MODEL_NAME}.tar.bz2" -C models
  rm -f "models/${MODEL_NAME}.tar.bz2"
else
  echo "[3/4] 检测到本地 SenseVoiceSmall-int8 模型已就绪，跳过下载。"
fi

echo "[4/4] 启动嘉兴南湖雷迪森酒店 AgentSDK 服务 ..."
exec .venv/bin/python -u main.py
