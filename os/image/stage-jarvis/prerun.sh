#!/bin/bash -e
# Start from the previous stage's root filesystem (the Raspberry Pi desktop).
if [ ! -d "${ROOTFS_DIR}" ]; then
  copy_previous
fi
