"""Shell autocompletion script generators for bash, zsh, fish, and PowerShell."""

from __future__ import annotations

COMMANDS = [
    "init",
    "send",
    "compose",
    "fetch",
    "inbox",
    "read",
    "reply",
    "forward",
    "mark",
    "move",
    "archive",
    "delete",
    "watch",
    "tui",
    "ui",
    "oauth",
    "account",
    "contact",
    "template",
    "signature",
    "draft",
    "history",
    "log",
    "doctor",
    "completion",
    "help",
]

BASH_SCRIPT = """# t-mail bash completion
# Add to ~/.bashrc: eval "$(tmail completion bash)"
_tmail_complete() {
    local cur prev words cword
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"

    if [[ $COMP_CWORD -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "__COMMANDS__" -- "$cur") )
        return 0
    fi

    case "$prev" in
        -t|--to|-c|--cc|-b|--bcc)
            COMPREPLY=( $(compgen -W "$(tmail _complete contacts 2>/dev/null)" -- "$cur") )
            return 0
            ;;
        --template)
            COMPREPLY=( $(compgen -W "$(tmail _complete templates 2>/dev/null)" -- "$cur") )
            return 0
            ;;
        --account)
            COMPREPLY=( $(compgen -W "$(tmail _complete accounts 2>/dev/null)" -- "$cur") )
            return 0
            ;;
        -a|--attach|-f|--body-file|--inline)
            COMPREPLY=( $(compgen -f -- "$cur") )
            return 0
            ;;
    esac

    case "${COMP_WORDS[1]}" in
        send)
            COMPREPLY=( $(compgen -W "-t --to -c --cc -b --bcc -s --subject -m --body -f --body-file -a --attach --inline --zip --md --markdown --html --template --var --account --reply-to --no-signature -e --edit --draft --dry-run --confirm --max-size-mb" -- "$cur") )
            ;;
        fetch|inbox)
            COMPREPLY=( $(compgen -W "-f --folder --unread --from --search --folders --with-body --preview --account --json" -- "$cur") )
            ;;
        read)
            COMPREPLY=( $(compgen -W "-f --folder --mark-read --save-attachments --account --json" -- "$cur") )
            ;;
        reply)
            COMPREPLY=( $(compgen -W "--all -m --body -f --body-file -a --attach -e --edit --md --markdown --account --dry-run --draft -y --yes" -- "$cur") )
            ;;
        forward)
            COMPREPLY=( $(compgen -W "-t --to -c --cc -b --bcc -m --body -a --attach -e --edit --no-original-attachments --account --dry-run --draft" -- "$cur") )
            ;;
        mark)
            COMPREPLY=( $(compgen -W "--read --unread --star --unstar -f --folder --account" -- "$cur") )
            ;;
        account)
            COMPREPLY=( $(compgen -W "list use show remove test set-password secure" -- "$cur") )
            ;;
        contact)
            COMPREPLY=( $(compgen -W "add list search remove" -- "$cur") )
            ;;
        template)
            COMPREPLY=( $(compgen -W "add list show remove" -- "$cur") )
            ;;
        draft)
            COMPREPLY=( $(compgen -W "list show send remove" -- "$cur") )
            ;;
        oauth)
            COMPREPLY=( $(compgen -W "login status revoke" -- "$cur") )
            ;;
        help)
            COMPREPLY=( $(compgen -W "overview examples auth termux all __COMMANDS__" -- "$cur") )
            ;;
    esac
}
complete -F _tmail_complete tmail
complete -F _tmail_complete t-mail
"""

ZSH_SCRIPT = """#compdef tmail t-mail
# Add to ~/.zshrc: eval "$(tmail completion zsh)"
_tmail() {
    local -a commands
    commands=(
        'init:Interactive account setup wizard'
        'send:Send an email from the command line'
        'compose:Interactive terminal or $EDITOR compose'
        'fetch:Fetch latest N emails via IMAP'
        'read:Read an email by index or UID'
        'reply:Reply to a fetched email with threading'
        'forward:Forward a fetched email with attachments'
        'mark:Mark messages read/unread/starred'
        'move:Move messages to another IMAP folder'
        'archive:Archive messages'
        'delete:Move messages to Trash (or expunge)'
        'watch:Watch inbox for newly arriving mail'
        'tui:Opt-in terminal inbox UI'
        'oauth:Manage OAuth2 (XOAUTH2) login'
        'account:Manage configured accounts'
        'contact:Manage contact aliases & groups'
        'template:Manage reusable templates'
        'signature:Manage signatures'
        'draft:Manage saved drafts'
        'history:View local send log'
        'doctor:Run diagnostics & security audit'
        'completion:Print shell completion script'
        'help:Show built-in manual & topic guides'
    )

    if (( CURRENT == 2 )); then
        _describe 'command' commands
        return
    fi

    case "${words[CURRENT-1]}" in
        -t|--to|-c|--cc|-b|--bcc)
            local -a contacts
            contacts=(${(f)"$(tmail _complete contacts 2>/dev/null)"})
            _describe 'contact' contacts
            return
            ;;
        --template)
            local -a templates
            templates=(${(f)"$(tmail _complete templates 2>/dev/null)"})
            _describe 'template' templates
            return
            ;;
        --account)
            local -a accounts
            accounts=(${(f)"$(tmail _complete accounts 2>/dev/null)"})
            _describe 'account' accounts
            return
            ;;
        -a|--attach|-f|--body-file|--inline)
            _files
            return
            ;;
    esac
}
compdef _tmail tmail t-mail
"""

FISH_SCRIPT = """# t-mail fish completion
# Save to ~/.config/fish/completions/tmail.fish:
#   tmail completion fish > ~/.config/fish/completions/tmail.fish
for cmd in tmail t-mail
    complete -c $cmd -n "__fish_use_subcommand" -a "__COMMANDS__"
    complete -c $cmd -l to -s t -xa "(tmail _complete contacts 2>/dev/null)"
    complete -c $cmd -l cc -s c -xa "(tmail _complete contacts 2>/dev/null)"
    complete -c $cmd -l bcc -s b -xa "(tmail _complete contacts 2>/dev/null)"
    complete -c $cmd -l template -xa "(tmail _complete templates 2>/dev/null)"
    complete -c $cmd -l account -xa "(tmail _complete accounts 2>/dev/null)"
end
"""

POWERSHELL_SCRIPT = """# t-mail PowerShell completion
# Add to $PROFILE: tmail completion powershell | Out-String | Invoke-Expression
Register-ArgumentCompleter -Native -CommandName tmail, t-mail -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)
    $tokens = $commandAst.CommandElements | ForEach-Object { $_.ToString() }
    $commands = @(__PS_COMMANDS__)
    if ($tokens.Count -le 2) {
        $commands | Where-Object { $_ -like "$wordToComplete*" } | ForEach-Object {
            [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_)
        }
        return
    }
    $prev = $tokens[$tokens.Count - 2]
    $dynamic = @()
    if ($prev -in @('-t','--to','-c','--cc','-b','--bcc')) {
        $dynamic = (tmail _complete contacts 2>$null)
    } elseif ($prev -eq '--template') {
        $dynamic = (tmail _complete templates 2>$null)
    } elseif ($prev -eq '--account') {
        $dynamic = (tmail _complete accounts 2>$null)
    }
    $dynamic | Where-Object { $_ -like "$wordToComplete*" } | ForEach-Object {
        [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_)
    }
}
"""


def generate_completion(shell: str) -> str:
    s = shell.strip().lower()
    joined = " ".join(COMMANDS)
    if s == "bash":
        return BASH_SCRIPT.replace("__COMMANDS__", joined)
    if s == "zsh":
        return ZSH_SCRIPT
    if s == "fish":
        return FISH_SCRIPT.replace("__COMMANDS__", joined)
    if s in ("powershell", "pwsh"):
        ps_list = ", ".join(f"'{c}'" for c in COMMANDS)
        return POWERSHELL_SCRIPT.replace("__PS_COMMANDS__", ps_list)
    raise ValueError(f"Unsupported shell '{shell}'. Choose from: bash, zsh, fish, powershell.")
