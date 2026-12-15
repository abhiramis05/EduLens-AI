#!/bin/bash

# Check if commit message is provided
if [ -z "$1" ]; then
  echo "❌ Usage: ./finish_work.sh 'Commit message here'"
  exit 1
fi

commit_msg="$1"

# Get current branch
current_branch=$(git branch --show-current)

# Ensure we are not on master
if [ "$current_branch" == "master" ]; then
  echo "❌ You are on master. Switch to your feature branch before running this."
  exit 1
fi

# Stage all changes
git add .

# Commit with provided message
git commit -m "$commit_msg"

# Switch to master
git checkout master

# Merge the feature branch
git merge $current_branch

# Delete the feature branch
git branch -d $current_branch

echo "✅ Branch '$current_branch' merged into master and deleted."
