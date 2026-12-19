#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu 24.04 (x86_64 or arm64) pilot VM: Docker Engine + Compose plugin from Docker's
# official apt repository, a 4 GB swap file (headroom for embedding batches), and unattended security updates.
# Run as the login user with sudo rights:  bash deploy/vm-setup.sh   (then log out and back in once).
set -euo pipefail
sudo apt-get update -q
sudo apt-get install -y -q ca-certificates curl gnupg unattended-upgrades
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt-get update -q
sudo apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
if ! swapon --show | grep -q /swapfile; then
  sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
sudo dpkg-reconfigure -f noninteractive unattended-upgrades
docker --version || true
echo "Docker installed. Log out and back in (docker group), then run: deploy/pilot.sh up"
