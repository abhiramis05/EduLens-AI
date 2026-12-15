#!/bin/bash

# Ensure we are on master
git checkout master
git pull

# Create a new branch with timestamp
branch_name="phase2_$(date +%Y%m%d_%H%M)"
git checkout -b $branch_name

echo "✅ New branch created: $branch_name"
echo "Now start your work here. Commit changes with git add . and git commit -m 'your message'"
