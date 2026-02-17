#!/bin/bash
# Setup RAM disk for fast state storage
# Run once during system setup (requires sudo)
#
# The RAM disk stores the active routine state for instant access.
# This eliminates disk I/O latency for state reads/writes.

set -e

RAMDISK_PATH="/mnt/ramdisk"
RAMDISK_SIZE="10M"

echo "Setting up RAM disk at ${RAMDISK_PATH}..."

# Create mount point if it doesn't exist
if [ ! -d "$RAMDISK_PATH" ]; then
    sudo mkdir -p "$RAMDISK_PATH"
    echo "Created directory: $RAMDISK_PATH"
fi

# Check if already mounted
if mountpoint -q "$RAMDISK_PATH" 2>/dev/null; then
    echo "RAM disk already mounted at $RAMDISK_PATH"
else
    # Mount RAM disk
    sudo mount -t tmpfs -o size=$RAMDISK_SIZE tmpfs "$RAMDISK_PATH"
    echo "Mounted RAM disk: $RAMDISK_SIZE at $RAMDISK_PATH"
fi

# Set permissions for admin user
if id "admin" &>/dev/null; then
    sudo chown admin:admin "$RAMDISK_PATH"
else
    # Fall back to current user
    sudo chown $USER:$USER "$RAMDISK_PATH"
fi
sudo chmod 755 "$RAMDISK_PATH"

echo "RAM disk setup complete!"

# Add to fstab for persistence across reboots
FSTAB_ENTRY="tmpfs $RAMDISK_PATH tmpfs nodev,nosuid,size=$RAMDISK_SIZE 0 0"

if ! grep -q "$RAMDISK_PATH" /etc/fstab 2>/dev/null; then
    echo "Adding RAM disk to /etc/fstab for persistence..."
    echo "$FSTAB_ENTRY" | sudo tee -a /etc/fstab > /dev/null
    echo "Added to /etc/fstab"
else
    echo "RAM disk already in /etc/fstab"
fi

echo ""
echo "Done! RAM disk is ready at $RAMDISK_PATH"
echo "State file will be stored at: ${RAMDISK_PATH}/state.pkl"
echo ""
echo "Benefits:"
echo "  - Zero disk I/O for state operations"
echo "  - ~0ms read/write latency"
echo "  - Automatic cleanup on reboot"
