#!/usr/bin/env bash
set -e
# Quick bootstrap for Raspberry Pi OS (Bookworm)
sudo apt update
sudo apt install -y python3-pip python3-pyaudio python3-picamera2 libportaudio2 libatlas-base-dev
pip3 install --upgrade pip
pip3 install -r requirements.txt

# Export your key or put it in ~/.bashrc
# export DASHSCOPE_API_KEY=sk-xxxxxxxxxxxxxxxxxxxxxxxx

python3 pi_Camera.py
