// GitHub requests originate in the browser. Never pass workspace credentials here.
export function source(value, path) {
  const match = /^(?:https:\/\/github\.com\/)?([A-Za-z0-9-]{1,39}\/[A-Za-z0-9_.-]{1,100})(?:\/pull\/([1-9]\d{0,9}))?\/?$/.exec(value.trim());
  if (!match || ['.', '..'].includes(match[1].split('/')[1]) || Number(match[2]) > 2147483647)
    throw new Error('Paste a GitHub repository or pull request URL, such as https://github.com/team/api/pull/12.');
  if (path.length > 240 || !/^[a-zA-Z0-9_./-]+\.json$/.test(path) || path.split('/').some(p=>['','.','..'].includes(p)))
    throw new Error('Enter a relative JSON path such as docs/openapi.json.');
  return {repository: match[1], pull: Number(match[2]) || null, spec_path: path};
}

export function parseContract(text) {
  try {
    const doc=JSON.parse(text);
    if (/^3\.[01]\.\d+$/.test(doc?.openapi) && doc.paths && typeof doc.paths==='object') return doc;
  } catch { /* Give the same actionable message for YAML or invalid JSON. */ }
  throw new Error('Use a bundled OpenAPI 3.0 or 3.1 JSON file with a paths object.');
}

export function github(config, token) {
  const {repository,pull,spec_path}=config;
  async function request(path, body) {
    const res=await fetch('https://api.github.com/repos/'+repository+path,{
      method:body?'POST':'GET', credentials:'omit', cache:'no-store', redirect:'error',
      headers:{Accept:'application/vnd.github+json',...(token?{Authorization:'Bearer '+token}:{}),
        ...(body?{'Content-Type':'application/json'}:{})},
      body:body?JSON.stringify(body):undefined,signal:AbortSignal.timeout(18000)
    }).catch(()=>{throw new Error('GitHub is unreachable. Check your network and use the current repository URL.');});
    if (!res.ok) {
      if (res.status===404) throw new Error('GitHub could not find the '+(path.startsWith('/contents/')?'file at '+spec_path:'repository or PR')+'. Check the URL, path and private repository access.');
      if ([401,403,429].includes(res.status)) throw new Error('GitHub denied access. Check the token, repository permissions and rate limit.');
      throw new Error('GitHub returned '+res.status+'. Check the repository and revision.');
    }
    return res.json();
  }
  async function revision() {
    let sha;
    if (pull) {
      const pr=await request('/pulls/'+pull);
      if (pr.state!=='open' || pr.head.repo?.full_name?.toLowerCase()!==repository.toLowerCase())
        throw new Error('Choose an open PR whose branch belongs to this repository.');
      sha=pr.head.sha;
    } else {
      const repo=await request('');
      sha=(await request('/commits/'+encodeURIComponent(repo.default_branch))).sha;
    }
    if (!/^[a-f0-9]{40}$/.test(sha)) throw new Error('GitHub did not return a commit for this revision.');
    return sha;
  }
  return {
    async read(){
      const sha=await revision();
      const file=await request('/contents/'+spec_path+'?ref='+sha);
      if(file.type!=='file'||file.encoding!=='base64'||file.size>1000000)
        throw new Error('Choose a bundled JSON file up to 1 MB in the selected GitHub revision.');
      const bytes=Uint8Array.from(atob(file.content),c=>c.charCodeAt(0));
      return {sha, candidate:parseContract(new TextDecoder().decode(bytes))};
    },
    async publish(sha, body){
      if (!pull || !token) throw new Error('Add a token with pull request write access to publish.');
      if (await revision()!==sha) throw new Error('This PR has changed. Run the comparison again before publishing.');
      const result=await request('/issues/'+pull+'/comments',{body});
      return result.id;
    }
  };
}
