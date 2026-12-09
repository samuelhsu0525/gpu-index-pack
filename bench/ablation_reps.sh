#!/bin/bash
# The ablation study repeated (rebuttal): REPS full runs of ablation.sh, summarized as mean and standard deviation.
HERE=$(cd "$(dirname "$0")" && pwd)
for r in $(seq ${REPS:-3}); do echo "######## rep $r"; "$HERE/ablation.sh"; done
