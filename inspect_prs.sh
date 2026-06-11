#!/bin/bash

# Ensure gh and jq are installed
if ! command -v gh &> /dev/null || ! command -v jq &> /dev/null; then
    echo "Error: Both 'gh' (GitHub CLI) and 'jq' are required to run this script."
    exit 1
fi

# ==============================================================================
# CONFIGURATION: TARGET REPOSITORIES
# ==============================================================================
REPOS=(
    "SUSE/qe-sap-deployment"
    "os-autoinst/os-autoinst-distri-opensuse"
)

# ==============================================================================
# CLI ARGUMENTS HELP MENU
# ==============================================================================
usage() {
    echo "Usage: $0 [OPTIONS]"
    echo "Options:"
    echo "  -y YEAR   Filter by Year (e.g., -y 2026)"
    echo "  -m MONTH  Filter by Month (e.g., -m 05)"
    echo "  -w WEEK   Filter by ISO Week number (e.g., -w 21)"
    echo "  -d DATE   Filter by Exact Date YYYY-MM-DD (e.g., -d 2026-05-21)"
    echo "  -h        Show this help message"
    exit 1
}

# Initialize filter variables
FILTER_YEAR=""
FILTER_MONTH=""
FILTER_WEEK=""
FILTER_DATE=""

# Parse flags passed to the script
while getopts "y:m:w:d:h" opt; do
    case "${opt}" in
        y) FILTER_YEAR=${OPTARG} ;;
        m) FILTER_MONTH=${OPTARG} ;;
        w) FILTER_WEEK=${OPTARG} ;;
        d) FILTER_DATE=${OPTARG} ;;
        h|*) usage ;;
    esac
done

# ------------------------------------------------------------------------------
# BUILD SERVER-SIDE SEARCH QUERY (Targeting both creation and merge actions)
# ------------------------------------------------------------------------------
SERVER_SEARCH="author:@me is:pr"
if [ -n "$FILTER_DATE" ]; then
    SERVER_SEARCH="$SERVER_SEARCH (created:${FILTER_DATE} OR merged:${FILTER_DATE})"
elif [ -n "$FILTER_YEAR" ] && [ -n "$FILTER_MONTH" ]; then
    SERVER_SEARCH="$SERVER_SEARCH (created:${FILTER_YEAR}-${FILTER_MONTH} OR merged:${FILTER_YEAR}-${FILTER_MONTH})"
elif [ -n "$FILTER_YEAR" ]; then
    SERVER_SEARCH="$SERVER_SEARCH (created:${FILTER_YEAR} OR merged:${FILTER_YEAR})"
fi

# ==============================================================================
# MAIN EXECUTION
# ==============================================================================

echo "# GitHub PR Activity Log"
echo "Active Filters -> Year: ${FILTER_YEAR:-ALL}, Month: ${FILTER_MONTH:-ALL}, Week: ${FILTER_WEEK:-ALL}, Date: ${FILTER_DATE:-ALL}"
echo "---"


for REPO in "${REPOS[@]}"; do
    
    # Execute search query on GitHub's engine
    PR_LIST=$(gh pr list --repo "$REPO" --limit 200 --search "$SERVER_SEARCH" --json number --jq '.[].number')

    if [ -z "$PR_LIST" ]; then
        continue
    fi

    for PR in $PR_LIST; do
        # Fetch data including both creation and merge timestamps
        PR_DATA=$(gh pr view "$PR" --repo "$REPO" --json title,createdAt,mergedAt,state,body,commits)

        TITLE=$(echo "$PR_DATA" | jq -r '.title')
        BODY=$(echo "$PR_DATA" | jq -r '.body')
        
        # Parse Creation Date
        CREATED=$(echo "$PR_DATA" | jq -r '.createdAt')
        PR_C_YEAR=$(date -d "$CREATED" +"%Y")
        PR_C_MONTH=$(date -d "$CREATED" +"%m")
        PR_C_WEEK=$(date -d "$CREATED" +"%V")
        PR_C_DATE=$(date -d "$CREATED" +"%Y-%m-%d")

        # Parse Merge Date (Safe fallback if PR is open/unmerged)
        MERGED_RAW=$(echo "$PR_DATA" | jq -r '.mergedAt // ""')
        if [ "$MERGED_RAW" = "null" ] || [ -z "$MERGED_RAW" ]; then
            MERGED=""
        else
            MERGED="$MERGED_RAW"
            PR_M_YEAR=$(date -d "$MERGED" +"%Y")
            PR_M_MONTH=$(date -d "$MERGED" +"%m")
            PR_M_WEEK=$(date -d "$MERGED" +"%V")
            PR_M_DATE=$(date -d "$MERGED" +"%Y-%m-%d")
        fi

        # ----------------------------------------------------------------------
        # Evaluate Event Eligibility
        # ----------------------------------------------------------------------
        MATCH_CREATED=true
        if [ -n "$FILTER_YEAR" ]  && [ "$PR_C_YEAR" != "$FILTER_YEAR" ];   then MATCH_CREATED=false; fi
        if [ -n "$FILTER_MONTH" ] && [ "$PR_C_MONTH" != "$FILTER_MONTH" ];  then MATCH_CREATED=false; fi
        if [ -n "$FILTER_WEEK" ]  && [ "$PR_C_WEEK" != "$FILTER_WEEK" ];   then MATCH_CREATED=false; fi
        if [ -n "$FILTER_DATE" ]  && [ "$PR_C_DATE" != "$FILTER_DATE" ];   then MATCH_CREATED=false; fi

        MATCH_MERGED=true
        if [ -z "$MERGED" ]; then 
            MATCH_MERGED=false
        else
            if [ -n "$FILTER_YEAR" ]  && [ "$PR_M_YEAR" != "$FILTER_YEAR" ];   then MATCH_MERGED=false; fi
            if [ -n "$FILTER_MONTH" ] && [ "$PR_M_MONTH" != "$FILTER_MONTH" ];  then MATCH_MERGED=false; fi
            if [ -n "$FILTER_WEEK" ]  && [ "$PR_M_WEEK" != "$FILTER_WEEK" ];   then MATCH_MERGED=false; fi
            if [ -n "$FILTER_DATE" ]  && [ "$PR_M_DATE" != "$FILTER_DATE" ];   then MATCH_MERGED=false; fi
        fi

        # ----------------------------------------------------------------------
        # Shared Formatting Engine (Regex Cleanup)
        # ----------------------------------------------------------------------
        if $MATCH_CREATED || $MATCH_MERGED; then
            CLEANED_BODY=$(echo "$BODY" | \
                sed -E '/#+ *Verif/d' | \
                sed '/openqa\.suse\.de/d' | \
                sed '/openqaworker15\.qa\.suse\.cz/d' | \
                sed '/openqaworker15\.qe\.prg2\.suse\.org/d' | \
                sed -E '/^[[:space:]]*##+/d' | \
                sed -E '/(sle|opensuse|leap)-[0-9]/d' | \
                sed -E 's/^[[:space:] ]*$//' | \
                cat -s)
            COMMITS=$(echo "$PR_DATA" | jq -r '.commits[] | "- " + .messageHeadline + (if .messageBody != "" then "\n  " + .messageBody else "" end)')
        fi

        # ----------------------------------------------------------------------
        # Output Blocks
        # ----------------------------------------------------------------------
        # 1. Print Creation Event
        if $MATCH_CREATED; then
            echo "## 🟢 [CREATED] PR #$PR ($REPO)"
            echo "**Title:** $TITLE  "
            echo "**Timestamp:** $CREATED (Week: $PR_C_WEEK)  "
            echo "### 📝 Description"
            echo "${CLEANED_BODY:-*[No Description]*}"
            echo "### 💻 Commits"
            echo "$COMMITS"
            echo "---"
        fi

        # 2. Print Merge Event (Will output separately, even if it's the same PR)
        if $MATCH_MERGED; then
            echo "## 🟣 [MERGED] PR #$PR ($REPO)"
            echo "**Title:** $TITLE  "
            echo "**Timestamp:** $MERGED (Week: $PR_M_WEEK)  "
            echo "### 📝 Description"
            echo "${CLEANED_BODY:-*[No Description]*}"
            echo "### 💻 Commits"
            echo "$COMMITS"
            echo "---"
        fi

    done
done
