#!/usr/bin/env bash
# The commit each release of the doodba template is, and the copier run
# that renders those commits.
#
# copier knows the template by its tags: the pin of the panel is one, and
# ``_commit`` in a project's ``.copier-answers.yml`` is another, which
# ``copier update`` renders again, with its tasks, before the pin. Handing
# copier a commit in place of the pin leaves that second one as it is, and
# where the tag is no longer on the commit copier takes it for an older
# version and refuses the update (copier 9.11.0 and 9.19.1, 31-dec-2026).
# So the tags stay in the settings and in the answers, and copier gets a
# copy of the template where each is on the commit written here.
#
# A bump of the pin adds its line (runbook RB-15). The commit is the second
# column of:
#
#     git ls-remote --tags https://github.com/Tecnativa/doodba-copier-template
#
# or, for an annotated tag, that of its ``^{}`` line.

# Print the known releases of Tecnativa's template, a tag and its commit
# per line.
ic_template_commits() {
    cat <<'COMMITS'
v0.1.0 e65754cb7fde8fdd487811c2543d9c7235ef094c
v1.0.0 2f8bfcbb28854f4adaddec7c00815776fb1852e8
v1.0.1 687326a0910f00ed81fe05a3646713571c1f079b
v1.1.0 e9ca206a51031dbc6a76b5f9f9ef535fccd5e35a
v1.2.0 594a6bb3f5c5195c6233a597f1f26f86c19d3c2d
v1.2.1 d6cc62b495cfb9863a79090e0c52184a6b96afe0
v1.3.0 636296f597dafb45d6fceaee77cdbfa2c689bbbd
v1.4.0 1d22223e9bc6546f537fa73b30c4951100f74487
v1.4.1 2442c39d858733290e66f480d1e2b7fb1748e240
v1.4.2 99aaa053b19cea102ff412255c157159a919217e
v1.5.0 5823c58c5d8e938264dbd3cc4011160a9f790b12
v1.5.1 22355eddf1829ddbc829c013e6d6f5d7cf456657
v1.5.2 6b5ccf66d1d38be5e4012a982c19baa2105e49fe
v1.5.3 c91c59e5745d4e153e83e09a8567792cfb0d719e
v1.5.4 1379cb7861e3a5fa5b8a8583eae313b26714c75c
v1.5.5 3d1e5429ca6b8681b80ba877f495cb5bd05b258a
v1.5.6 ff01310a754d892e697f1aa73b48a08fce8655ff
v1.6.0 4132ea28fd8fdb7bf509d22a0962b0afa4a4b9ae
v1.7.0 7bb93145b8b4ac753877178d5a07b779e1a460b0
v1.7.1 ae1bb284a2a7ecc25b6fec7200ef8ba2a9b0bec9
v1.8.0 1381426f5640533d723eac74b84f72a821d17785
v1.8.1 ab7a378e473ab3b15a5db811f33715024c9f2b44
v2.0.0 49a6e6825b68118a78f8a7de1d38647d8e65ef09
v2.0.1 2a681cb980449edfd8ac0b8f29b70a98c5e829e1
v2.0.2 dbaecbd1c60c86531e3b1ba0941dc85ef6ab79a4
v2.0.3 24e095e036006092227ff11ce6b31489e292c963
v2.1.0 7a0480f2b1f2d71ffeeb2f263ec998e17cae59d3
v2.1.1 d012290ed822161131174f5e417cd5c314c78dfd
v2.2.0 d2894bfbaa601dfc20df79d7ccaef9d4447671fa
v2.2.1 4b9e18ef5bc967330139c477ef408eab219663e0
v2.3.0 4b85e88858b2e56aa1be25adacdd5d9953897198
v2.4.0 2533181c150acae3518de6e6683bcf3c764dcd8f
v2.4.1 ca94cb961e598ec5d2db4073030e5dd6319283c8
v2.4.2 0b53dd632ac1e2cd05e950f6b5dd56578f1567ed
v2.5.0 3ca4c8affaa3de2f42246db88f0b21e9fb1a955b
v2.5.1 3ca4c8affaa3de2f42246db88f0b21e9fb1a955b
v2.5.2 eaa07d6baa8d8a50871c1744de82ba58906b6b56
v2.5.3 0365f652e79c8dd1a6e89720172371ddfb5558bb
v2.6.0 469365ea4827a6da2985dfd1957c530717d5f8a4
v2.6.1 7722ea20c7417ed5c288751b38363d194f5bf1e3
v2.7.0 28304c45d6423f3db8adc3bc96b9df2913f6514d
v2.7.1 72b97c1bafa69b9474ff948f08914e12d3a326f3
v2.8.0 812a3eb03d28ce3a45d45ad983db5c5167d52977
v3.0.0 d1bfd6b62e55edd4998f9b5f0e8eecf42ee10358
v3.1.0 da4f927862c14df3606b334b01946e2773dfbcba
v3.2.0 ffa92d1b014db9af13c41e2a8e8878fcaa9dfce9
v4.0.0 6e9721b9e644d2c966291ff9b13fc64696e04117
v4.1.0 60c5b3c7febd4300e23b379ed77fd9cd7bf493b0
v4.2.0 38970f25cbeab810a273d7e5dade36f50c965976
v4.2.1 efe18ddb3fd5f6317071afb8a3b30de7e276dcf6
v5.0.0 958598ee63f8ab5a9b0a5bf715cd78dc0325f9ce
v5.1.0 76e037a4b4527921fecc49f54c5bc0e288d5fa57
v5.1.1 b9e1f2a01ba68a9a7e4162c5e9bc0e1d02d40715
v5.1.2 5b142f5591f31ad7c0f638ec4e1f6fc23a17b081
v5.1.3 22fc0883a0bb24b445d12be6fd687da36e007e72
v5.1.4 d8112b6f83c3c63bfc90b14a9277d58fa5b5874f
v5.2.0 9e48836230b19afc25103776f86077b3c5037b40
v5.3.0 f16565ea8c7acd9b4cb563b25e965145d39d2663
v5.3.1 cebc7e89761f066fa32e88a03477bc5d40f54f8e
v5.3.2 b1b0d27382ed63a8b2af43bf4195158d4a5f0878
v5.3.3 c9c56eacb6ee2788821d30ef7cb667132dea9948
v5.3.4 9522a6ddcda8a9f752a2fce26d1acc666400782b
v5.3.5 b871898d2fcb9052b7961cec89a63aa968c130cd
v6.0.0 56ea28e2da5105309daa9445d4541ef0ed093d81
v6.0.1 da2eebd3825fbd58bd578cd44a1d304b32f15224
v6.1.0 9452951b71f184d5e1aa94da0c7a59feb1486f0c
v6.1.1 678b4d4a6490f0861cdefa70720b768c120f5e87
v6.1.2 5b755182c3c7b0cb50bc1c0e3b16b95df3304f2c
v6.1.3 e2bc946fa20edc34e9007c40c3d41e0491710fca
v6.1.4 93894b677310632d9a1d984d304b340a3a4d60f8
v6.1.5 e2f4efdab336d5cd32c327a007983011e1e4edbb
v7.0.0 911397eefb4c95f7752a2b34f29199db40c28cea
v7.0.1 964b6241f56965d2305a251b666b4c4f8193909c
v7.0.2 4c33dd2f09dab4426dc605536848d0430705a857
v7.0.3 1c132cee399df17db7d6697e3269e88431b360e0
v7.0.4 1aa218f80f8724ec2f5e3cef401523e8aae125bb
v7.0.5 b7e819ced13e87f9128619fa6b6b22ec30f1eb4f
v8.0.0 0649302de60d39a4a974b9d256ca3d486ae394db
v8.1.0 f3df4ad5030e632d8a8f44b1666286738ce13210
v8.2.0 4c84f900c2e9dcc353158c27a05f25203c451edf
v8.2.1 f160aadd60e19ecd8d2a8284fe2a7b1e9ae135a9
v8.3.0 cb3e32af6a2572cb0b1a7d0330dacd694d5d3f23
v8.3.1 a3ae5ea5ca7f312278e03a16b654f01295b1f35b
v8.3.2 e7b6e737bdf0bc3ad9e5bd8fdfebb799fccce40c
v8.3.3 61ccb4c9ae271056ce146fae6ecff8029b8d1970
v8.3.4 201f55a785a740c6464a7b1a8212d37732e5acc9
v8.3.5 cb8325e0e53e65734d5ecd88bcf42ccebe63a20e
v8.3.6 c0a193f059829a789d963128b294ffc65761ef2e
v8.3.7 264e1f2ad5c74d903525d08ee4ee9ecf5fbdfce8
v8.3.8 9f38742d4e172d0d202189c73a9c86b68d11353c
v8.3.9 a8f95c5a8536c1c0f4d41fd73519710a01e05556
v8.3.10 f01730a385c737587cf1e0fdcfa50a6d6b3c43a3
v8.4 b9d1428abe2ed99e7f2f4923463a0a1cef8b0c56
v8.4.1 35c67118e1bfb9a66e92d72afa8b24057d353635
v8.4.2 1046aa000c6ef4d410925b9d6bd3e08fdd12c1b7
v9.0.0 fd6442266cf2ede6be86b17204cf3eeaecd6080a
v9.0.1 515af77b5efaa846d7268f461d076d8141c56507
v9.0.2 599830bec70c5e0c91c5383f9b5c4e102770626a
v9.0.3 5ebad4c2e217d7c2ab52cb473c346422e33aad8b
v9.0.4 6eb1b817349e2ab2b92ab459817a5d21ac3283d2
v9.0.5 bd4712ea776b5e865be91a24534eacdfbf23baa3
v9.1.0 820fb0367548db720486f66b71c779652209988f
v9.1.1 78db64f6918aee89256677decad45b50e1d03a6b
v9.1.2 dfbd0b87cf2aea6aa507f4fcf4470b28f5aa679e
v9.1.3 54469ab93542cc1001501eeeef1052d5c50f4b65
v9.1.4 eff9b187784a7363d210fbe15612900afd6a9102
v9.2.0 bfde97071b5169f879fb11cf13e8d6035de13c6a
v9.3.0 d2ee027d5617fa77a0ffdb24320380155dd5f9fb
v9.4.0 e68870ddf506e264d91599989fe236c945adc62a
v9.4.1 ee73e86a273bbec2a65be9f366b57e4e62ece735
v9.5.0 62dc9da4b635e3c054c3692f91b463c72f2000a9
v9.6.0 751f74b4e36835398d07db29d55586af4acf300b
v9.6.1 842976dc45d4dd96c1938b89ea5636790d7d8a45
v9.7.0 d81af27eebfe589e570ef60b5b62b203a7164b5f
v9.7.1 58bfc7c4b78fac8dd1cdefcd7c44f66e3ef8eb8c
v9.7.2 b5da313bde99e3e2bfc3e90a2a5bfbbba7bbb840
v9.7.3 b5e3078c4f864039f91feb9f3fa030144f31ed69
v10.0.0 d0e06269f8806924ea240501fff62e339fcdf68f
v10.0.1 0c41ae7109410aedd1674fc70acd83c860c228fc
v10.0.2 282f1fea071c43a529abdb1af492f14508b147d9
v10.0.3 8d1fe1a3c75017553d5ae158b0e0660e6648b6f2
v10.0.4 3e3abee85f04bd6f0a83d0cf562c160c2e13b04a
v10.0.5 612ca90018b55dc68370228efc78385ef9096e58
v10.0.6 bfcbe6a4860cedca1d6e69787cda4b301db9913c
v10.0.7 fde9280f4b1335e4d96167161cd84673f4231ef1
v10.0.8 53ef8ee7f388219655689dcbc1f18e987d8d1317
v10.1.0 cf8ee3cc12c77b4857b09a09f0b442aa4d2c0290
v10.1.1 1c420fea065ff8d9e6b8037439d351f69cd95877
v10.2.0 86d6194dbdf4f65fbac8b2ec099cc1e2343039e6
v10.3.0 f5ab616e847a1900b2206ddaf0fa6d6ad076f5a6
COMMITS
}

# Print the commit of a release of the template, nothing for a ref that is
# none of the known ones (a branch, a commit, a newer release).
#
# Usage: ic_template_commit <ref>
ic_template_commit() {
    ic_template_commits | awk -v ref="$1" '$1 == ref { print $2 }'
}

# Print a value of a project's copier answers, nothing when it has none.
#
# Usage: ic_template_answer <dir> <key>
ic_template_answer() {
    [ -f "$1/.copier-answers.yml" ] || return 0
    sed -n "s/^$2: *['\"]\{0,1\}\([^'\" ]*\).*/\1/p" "$1/.copier-answers.yml" | head -n 1
}

# Print the URL copier downloads Tecnativa's template from, without its
# ``.git``, nothing for any other template: a fork has the same tags on
# commits of its own.
#
# Usage: ic_template_url <template>
ic_template_url() {
    local url="${1%.git}"
    url="${url#git+}"
    case "${url,,}" in
        gh:tecnativa/doodba-copier-template)
            printf 'https://github.com/%s\n' "${url#*:}" ;;
        https://github.com/tecnativa/doodba-copier-template \
        | git@github.com:tecnativa/doodba-copier-template)
            printf '%s\n' "$url" ;;
    esac
}

# Put a tag of a copy of the template on its known commit, and leave that
# commit no other tag but the two the run reads: copier writes in the
# answers the tag git describes the commit with, which could be another one
# there, and renders it on the next update.
#
# Both lines that say where the tag is go to stdout, which is what the
# panel reads of a step: it raises or closes its alert by them
# (``DeployInstanceExecutor._report_template_tags``).
#
# Usage: ic_template_settle <repo> <tag> <pin> <recorded>
# Returns 1 when the copy does not have the commit.
ic_template_settle() {
    local repo="$1" tag="$2" known found other
    known="$(ic_template_commit "$tag")"
    [ -n "$known" ] || return 0
    found="$(git -C "$repo" rev-parse -q --verify "refs/tags/$tag^{commit}" || true)"
    if [ "$found" != "$known" ]; then
        if ! git -C "$repo" cat-file -e "$known^{commit}" 2>/dev/null; then
            printf '[incubacloud] ERROR: %s\n' "the doodba template no longer has the commit of $tag this panel knows ($known; the tag is on ${found:-no commit}): copier did not run and nothing was rewritten (runbook RB-15)" >&2
            return 1
        fi
        ic_warn "the doodba template's $tag is on ${found:-no commit}, not on the commit this panel knows: rendering $known (runbook RB-15)" 2>&1
        git -C "$repo" update-ref "refs/tags/$tag" "$known" || return 1
    else
        ic_log "the doodba template's $tag is on the commit this panel knows: rendering $known"
    fi
    while read -r other; do
        [ "$other" = "$3" ] || [ "$other" = "$4" ] \
            || git -C "$repo" update-ref -d "refs/tags/$other" || return 1
    done < <(git -C "$repo" for-each-ref --points-at "$known" \
        --format='%(refname:lstrip=2)' refs/tags)
}

# Run copier with the known releases of the template on their commits.
#
# The template is downloaded once, its tags settled in that copy, and git
# reads the copy wherever copier asks for the template's URL, so what is
# checked is what is rendered and the answers keep the URL they had.
# Another template, or a run where neither ref is a known release, is
# copier as it is; a pin that is none is said in the log. In a subshell,
# so that the copy goes however the run ends (ic_remove_at_exit).
#
# Usage: ic_copier_pinned <template> <pin> <recorded> <copier args...>
#   <template>  the source as copier takes it
#   <pin>       the ref asked for, empty for the latest
#   <recorded>  the project's ``_commit``, empty on a deploy
# Returns copier's exit status, 1 when it did not run.
ic_copier_pinned() (
    local pin="$2" recorded="$3" url copy
    url="$(ic_template_url "$1")"
    shift 3
    if [ -n "$pin" ] && { [ -z "$url" ] || [ -z "$(ic_template_commit "$pin")" ]; }; then
        ic_log "the doodba template's $pin is not a release this panel knows the commit of: rendering what it is on now"
    fi
    if [ -z "$url" ] || [ -z "$(ic_template_commit "$pin")$(ic_template_commit "$recorded")" ]; then
        ic_copier "$@"
        exit
    fi
    copy="$(mktemp -d -t ic-template.XXXXXXXX)" || exit 1
    ic_remove_at_exit "$copy"
    git clone --quiet --bare "$url.git" "$copy/template.git" || exit 1
    ic_template_settle "$copy/template.git" "$pin" "$pin" "$recorded" || exit 1
    if [ "$recorded" != "$pin" ]; then
        ic_template_settle "$copy/template.git" "$recorded" "$pin" "$recorded" || exit 1
    fi
    # The URL without its ``.git``: git replaces the start of the address,
    # so it reads the copy with the ending or without it.
    export GIT_CONFIG_COUNT=1
    export GIT_CONFIG_KEY_0="url.$copy/template.insteadOf"
    export GIT_CONFIG_VALUE_0="$url"
    ic_copier "$@"
)
