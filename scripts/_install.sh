#!/bin/bash
apt-get clean
rm -f /var/cache/apt/archives/*.deb
rm -rf /var/lib/apt/lists/*
dpkg --configure -a 2>&1
apt-get update 2>&1 | tail -3
apt-get install -y zerofree 2>&1 | tail -5
df -h /
which zerofree xz truncate losetup
