'use strict';
const index = JSON.parse(document.querySelector('#offline-index').textContent);
const nav = document.querySelector('#task-nav');
const header = document.querySelector('#task-header');
const panel = document.querySelector('#task-panel');
const notice = document.querySelector('#notice');
const dialog = document.querySelector('#file-preview');
const previewBody = document.querySelector('#preview-body');
const imageTypes = {png:'image/png', jpg:'image/jpeg', jpeg:'image/jpeg', webp:'image/webp', gif:'image/gif', avif:'image/avif'};
const textSuffixes = /\.(jsonl?|md|txt|log|err|html?|css|[cm]?js|py|sh|toml|ya?ml|svg|csv|ts|tsx|jsx|xml|lock|ini|cfg|sql)$/i;
const labels = {success:'正常结束', timeout:'达到时限', failed:'失败'};
const tabLabels = {activity:'能力与外网',compare:'三视口对照',brief:'题目与参考图', trace:'执行轨迹', gallery:'产物图片', files:'文件'};
let current, activeTab = 'compare', epoch = 0, traceCache;
let panelURLs = [], dialogURLs = [];
const chunkCache = new Map();

function element(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function button(text, action, cls) {
  const node = element('button', text, cls);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

function clearURLs(urls) {
  for (const url of urls) URL.revokeObjectURL(url);
  urls.length = 0;
}

function makeURL(blob, where) {
  const url = URL.createObjectURL(blob);
  where.push(url);
  return url;
}

let selectedPackage;
let hasFooter = false;
function decodeChunk(data, rawSize) {
  const encoded = typeof data === 'string' ? data : new TextDecoder('ascii').decode(data);
  const decoded = atob(encoded);
  if (decoded.length !== rawSize) throw new Error('不完整的离线内容');
  return Uint8Array.from(decoded, value => value.charCodeAt(0));
}

async function fetchChunk(task, part) {
  const [relative, encodedSize, rawSize] = task.chunks[part];
  const id = task.id + '-' + part;
  if (chunkCache.has(id)) return chunkCache.get(id);
  const until = performance.now() + 20000;
  let encoded;
  while (true) {
    if (selectedPackage) {
      const position = Number(index.offset) + relative;
      encoded = new Uint8Array(await selectedPackage.slice(position,position+encodedSize).arrayBuffer());
      break;
    }
    const node = document.getElementById(id);
    if (node) {
      const value = node.textContent;
      if (value.length === encodedSize) { encoded = value; break; }
    }
    if (document.readyState !== 'loading' || performance.now() >= until) {
      throw new Error('浏览器未读到这部分数据。请用上方「选择本地 HTML」选中完整下载的同一个文件。');
    }
    await new Promise(resolve => setTimeout(resolve,85));
  }
  const data = decodeChunk(encoded,rawSize);
  chunkCache.set(id,data);
  if (chunkCache.size > 12) chunkCache.delete(chunkCache.keys().next().value);
  return data;
}

async function bytes(task, offset, length) {
  const parts = [];
  const end = offset + length;
  while (offset < end) {
    const part = Math.floor(offset / index.chunk);
    const data = await fetchChunk(task,part);
    const start = offset % index.chunk;
    const n = Math.min(end - offset,data.length - start);
    if (n <= 0) throw new Error('离线文件块不完整');
    parts.push(data.subarray(start,start+n));
    offset += n;
  }
  return parts;
}

function imageType(path) {
  return imageTypes[path.split('.').at(-1).toLowerCase()];
}

async function readFile(task, file, mime = 'application/octet-stream') {
  const [, offset, compressed, , method] = file;
  const packed = new Blob(await bytes(task, offset, compressed));
  if (method === 0) return new Blob([packed], {type:mime}).stream();
  if (method === 8) return packed.stream().pipeThrough(new DecompressionStream('deflate-raw'));
  throw new Error('ZIP 压缩格式不受支持');
}

function findFile(task, path) {
  return task.files.find(file => file[0] === path);
}

async function readText(task, file) {
  return new Response(await readFile(task, file)).text();
}

function prettySize(n) {
  if (n < 1024) return n + ' B';
  if (n < 1024 ** 2) return (n / 1024).toFixed(1) + ' KiB';
  return (n / 1024 ** 2).toFixed(1) + ' MiB';
}

function duration(seconds) {
  if (seconds == null) return '—';
  const s = Math.round(seconds);
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60].map(x => String(x).padStart(2,'0')).join(':');
}

function triggerDownload(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = element('a');
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

async function downloadEntry(task, file) {
  notice.textContent = '正在解包 ' + file[0];
  try {
    const blob = await new Response(await readFile(task, file)).blob();
    triggerDownload(blob, file[0].split('/').at(-1));
    notice.textContent = '已发起下载';
  } catch (error) { reportError(error); }
}

async function downloadTask(task) {
  try {
    const blob = new Blob(await bytes(task, 0, task.packed), {type:'application/zip'});
    triggerDownload(blob, task.id + '.zip');
    notice.textContent = '已发起整题 ZIP 下载';
  } catch (error) { reportError(error); }
}

function reportError(error) {
  notice.textContent = error.message;
}

async function textExcerpt(task, file) {
  const limit = 1000000;
  const decoder = new TextDecoder();
  const reader = (await readFile(task,file)).getReader();
  let text = '', remaining = limit;
  while (remaining > 0) {
    const {value, done} = await reader.read();
    if (done) break;
    const used = value.subarray(0, remaining);
    text += decoder.decode(used, {stream:true});
    remaining -= used.length;
  }
  if (remaining === 0) await reader.cancel().catch(() => {});
  return text + decoder.decode();
}

async function preview(task, file) {
  clearURLs(dialogURLs);
  document.querySelector('#preview-name').textContent = file[0];
  const body = element('div', '读取中…');
  previewBody.replaceChildren(body, button('下载原文件', () => downloadEntry(task,file)));
  if (!dialog.open) dialog.showModal();
  try {
    const mime = file[5] ? undefined : imageType(file[0]);
    if (mime) {
      const content = await new Response(await readFile(task,file,mime)).blob();
      if (!body.isConnected || !dialog.open) return;
      const image = element('img');
      image.alt = file[0];
      image.src = makeURL(new Blob([content], {type:mime}),dialogURLs);
      const zoom = button('原始尺寸', () => {
        zoom.textContent = image.classList.toggle('native-size') ? '适应窗口' : '原始尺寸';
      });
      body.style.overflow = 'auto';
      body.replaceChildren(zoom,image);
    } else if (file[5] || textSuffixes.test(file[0])) {
      const text = await textExcerpt(task,file);
      if (!body.isConnected) return;
      body.replaceChildren(element('pre',text));
      if (file[3] > 1000000) body.prepend(element('p','预览显示前 1 MB。可下载原文件查看全文。','hint'));
    } else {
      body.textContent = '二进制文件 · ' + prettySize(file[3]);
    }
  } catch (error) { body.textContent = error.message; }
}

dialog.addEventListener('close', () => clearURLs(dialogURLs));
document.querySelector('#preview-close').addEventListener('click', () => dialog.close());

function previewFigure(task, file, label) {
  const figure = element('figure');
  const image = element('img');
  image.alt = label;
  image.addEventListener('click', () => preview(task,file));
  image.tabIndex = 0;
  image.addEventListener('keydown', event => {
    if (event.key === 'Enter') preview(task,file);
  });
  figure.append(image,element('figcaption',label));
  const version = epoch;
  const mime = imageType(file[0]);
  readFile(task,file,mime).then(stream => new Response(stream).blob()).then(blob => {
    if (version !== epoch || !image.isConnected) return;
    image.src = makeURL(new Blob([blob],{type:mime}),panelURLs);
  }).catch(reportError);
  return figure;
}

function showTask(task) {
  if (current !== task) traceCache = undefined;
  current = task;
  for (const node of nav.querySelectorAll('button')) {
    node.setAttribute('aria-current', String(node.dataset.task === task.id));
  }
  const title = element('div',undefined,'title-row');
  title.append(element('h2',task.id),button('下载整题 ZIP · '+prettySize(task.packed),() => downloadTask(task),'primary'));
  const a = task.attempts.at(-1) || {usage:{tokens:{}}};
  const attemptLabel = task.attempts.length ? '第 '+a.number+' 次尝试' : '尚无尝试';
  const meta = element('p',undefined,'meta');
  for (const item of [labels[task.status] || task.status, attemptLabel, 'Actor '+duration(a.actor_seconds), 'GPU '+(a.gpu ?? '—'),
    task.start ? '有 start.sh' : '无 start.sh', task.files.length + ' 个内嵌文件']) {
    meta.append(element('span',item));
  }
  const tokens = a.usage.tokens;
  const nf = n => n == null ? '—' : n.toLocaleString('en-US');
  const usage = element('p','输入 Token '+nf(tokens.input_tokens)+' · 输出 Token '+nf(tokens.output_tokens)+
    (a.usage.source === 'claude_result' ? '' : ' · 来自已记录的流式事件'),'hint');
  header.replaceChildren(title,meta,usage);
  if (a.reason) header.append(element('p',a.reason,'hint'));
  showTab(activeTab);
}

function showTab(tab) {
  activeTab = tab;
  const version = ++epoch;
  clearURLs(panelURLs);
  notice.textContent = '';
  const tabs = element('div',undefined,'tabs');
  for (const [key,label] of Object.entries(tabLabels)) {
    const control = button(label,() => showTab(key));
    control.setAttribute('aria-pressed',String(tab === key));
    tabs.append(control);
  }
  const body = element('div');
  panel.replaceChildren(tabs,body);
  if (tab === 'compare') showCompare(current,body);
  if (tab === 'brief') showBrief(current,body,version);
  if (tab === 'activity') {
    body.append(element('p','工具记录列出 Actor 请求的外部 URL、搜索词和工具返回。网络观测区分首个 Actor 事件之前与之后的 DNS 查询和公网握手。','hint'));
    body.append(lazyText(current,findFile(current,'review/statistics.json'),'整题统计',true));
    for (const attempt of current.attempts) {
      const prefix = 'attempts/' + attempt.number + '/';
      body.append(lazyText(current,findFile(current,prefix+'activity.json'),'第 '+attempt.number+' 次 · 能力与访问证据',true));
      body.append(lazyText(current,findFile(current,prefix+'external-network.log'),'第 '+attempt.number+' 次 · 原始网络观测'));
    }
  }
  if (tab === 'trace') showTrace(current,body,version);
  if (tab === 'gallery') showGallery(current,body);
  if (tab === 'files') showFiles(current,body);
}

function lazyText(task, file, title, open = false) {
  const details = element('details');
  details.append(element('summary',title));
  if (!file) return details;
  const pre = element('pre','读取中…');
  details.append(pre);
  function load() { readText(task,file).then(text => pre.textContent = text).catch(reportError); }
  if (open) { details.open = true; load(); }
  else details.addEventListener('toggle', () => { if (details.open) load(); }, {once:true});
  return details;
}

function showCompare(task, body) {
  const capture = task.capture;
  const descriptions = {
    'start.sh-foreground':'用 Actor 的 start.sh 启动前台服务后截图 · 脚本保持运行',
    'start.sh':'复用生成的 start.sh 部署后截图',
    static:'静态预览 · 用本地文件服务器打开保存的网页'
  };
  body.append(element('p', descriptions[capture.mode] ?? capture.mode, 'hint'));
  if (capture.launch_error) body.append(element('p',capture.launch_error,'hint'));
  if (capture.result !== 'captured') {
    body.append(element('p','本次浏览器截图未完成 · ' + (capture.error || ''),'hint'));
  }
  body.append(element('p','参考图来自题目的冻结输入。右侧是本次离线审阅浏览器采集的整页图。Actor 自己保存的图像可在「产物图片」查看。','hint'));
  const options = element('div',undefined,'filter compare-controls');
  const target = element('div');
  body.append(options,target);
  const widths = {desktop:'桌面 · 1920 × 1080',tablet:'平板 · 1024 × 768',mobile:'手机 · 375 × 812'};
  const draw = (view) => {
    clearURLs(panelURLs);
    for (const button of options.querySelectorAll('button')) {
      const selected = button.dataset.view === view;
      button.setAttribute('aria-pressed',String(selected));
      button.classList.toggle('primary',selected);
    }
    const images = element('div',undefined,'comparison-grid');
    const reference = findFile(task,'input/prototypes/'+view+'.jpg');
    const output = findFile(task,'review/deployed/'+view+'.png');
    if (reference) images.append(previewFigure(task,reference,'目标图'));
    if (output) images.append(previewFigure(task,output,(capture.mode === 'static' ? '静态预览' : '审阅部署实拍') + ' · 整页截图'));
    else images.append(element('p','此视口的生成网页截图不可用。','hint'));
    target.replaceChildren(images);
    const details = capture.views[view];
    if (details) {
      target.append(element('p','Chromium 离线拍摄 · '+details.image.join(' × ')+' px · '+details.title,'hint'));
    }
  };
  for (const [view,label] of Object.entries(widths)) {
    const control = button(label,()=>draw(view));
    control.dataset.view = view;
    options.append(control);
  }
  draw('desktop');
}

function showBrief(task, body) {
  if (task.source) body.append(element('p',task.source,'hint'));
  body.append(lazyText(task,findFile(task,'input/original-instruction.md'),'原始任务指令',true));
  const prompt = task.files.find(f => /\/tmp\/v2w_prompt_.*\.txt$/.test(f[0]));
  body.append(lazyText(task,prompt,'Actor 实际使用的 Vision2Web L1 指令'));
  body.append(element('h3','三视口目标图'));
  const pictures = element('div',undefined,'preview-row');
  for (const [view,label] of [['desktop','桌面 1920 px'],['tablet','平板 1024 px'],['mobile','手机 375 px']]) {
    const file = findFile(task,'input/prototypes/'+view+'.jpg');
    if (file) pictures.append(previewFigure(task,file,label));
  }
  body.append(pictures);
}

function pagination(parent, page, pages, redraw) {
  const nav = element('div',undefined,'filter');
  const back = button('上一页',() => redraw(page - 1));
  const next = button('下一页',() => redraw(page + 1));
  back.disabled = page === 0;
  next.disabled = page >= pages - 1;
  nav.append(back,element('span',(page + 1) + ' / ' + Math.max(1,pages),'hint'),next);
  parent.append(nav);
}

function showGallery(task, body) {
  const imageFiles = task.files.filter(file => !file[5] && imageType(file[0]) &&
    (file[0].startsWith('workspace/') || file[0].includes('/tmp/')) &&
    !/\/(resources|prototypes|node_modules|\.git|node-compile-cache)\//.test(file[0]));
  const q = element('input');
  q.type = 'search';
  q.placeholder = '按截图或图片文件名过滤';
  q.setAttribute('aria-label', q.placeholder);
  const grid = element('div');
  body.append(q,grid);
  const draw = (page = 0) => {
    clearURLs(panelURLs);
    const chosen = imageFiles.filter(file => file[0].toLowerCase().includes(q.value.trim().toLowerCase()));
    const gallery = element('div',undefined,'gallery');
    for (const file of chosen.slice(page*12,(page+1)*12)) gallery.append(previewFigure(task,file,file[0]));
    grid.replaceChildren(element('p',chosen.length+' 张已保存图片','hint'),gallery);
    pagination(grid,page,Math.ceil(chosen.length/12),draw);
  };
  q.addEventListener('input',() => draw());
  draw();
}

function showFiles(task, body) {
  const bar = element('div',undefined,'filter');
  const filter = element('select');
  filter.setAttribute('aria-label','文件范围');
  for (const [value,label] of [['site','网页源文件'],['trace','原始轨迹和日志'],['input','题面与原始输入'],['tmp','中间文件'],['all','所有文件']]) {
    const option = element('option',label);
    option.value = value;
    filter.append(option);
  }
  const q = element('input');
  q.type = 'search';
  q.placeholder = '按路径过滤';
  q.setAttribute('aria-label',q.placeholder);
  bar.append(filter,q);
  const table = element('div');
  body.append(bar,table);
  const prefixes = {site:/^workspace\/(?!resources\/|prototypes\/|\.claude\/|logs\/|results\/)/,
    trace:/\/(?:trace\/|actor-|worker\.log|receipt\.json)/, input:/^input\/|^workspace\/(prototypes|resources)\//,
    tmp:/\/tmp\/|\/file-history\//, all:/.*/};
  const draw = (page = 0) => {
    const entries = task.files.filter(f => prefixes[filter.value].test(f[0]) && f[0].toLowerCase().includes(q.value.trim().toLowerCase()));
    table.replaceChildren(element('p',entries.length+' 个匹配文件','hint'));
    for (const item of entries.slice(page*36,(page+1)*36)) {
      const row = element('div',undefined,'file');
      row.append(button(item[0],() => preview(task,item),'file-name'),element('small',prettySize(item[3])),
        button('下载',() => downloadEntry(task,item)));
      table.append(row);
    }
    pagination(table,page,Math.ceil(entries.length/36),draw);
  };
  filter.addEventListener('change',() => draw());
  q.addEventListener('input',() => draw());
  draw();
}

const eventKinds = {prompt:'用户指令',text:'Actor 回复',thinking:'模型推理',tool_use:'工具调用',tool_result:'工具返回',system:'会话事件'};
function readEvents(text) {
  const entries = [];
  const names = new Map();
  for (const line of text.split('\n')) {
    if (!line) continue;
    let row;
    try { row = JSON.parse(line); } catch { continue; }
    const time = row.timestamp || '';
    const body = row.message?.content;
    if (typeof body === 'string' && row.type === 'user') {
      entries.push({kind:'prompt',time,value:body});
    } else if (Array.isArray(body)) {
      for (const item of body) {
        if (!item || typeof item !== 'object') continue;
        if (item.type === 'tool_use') {
          names.set(item.id,item.name);
          entries.push({kind:item.type,time,name:item.name,id:item.id,value:item.input});
        } else if (item.type === 'tool_result') {
          entries.push({kind:item.type,time,name:names.get(item.tool_use_id),id:item.tool_use_id,value:item.content,error:item.is_error});
        } else if (item.type === 'text' || item.type === 'thinking') {
          entries.push({kind:item.type,time,value:item[item.type]});
        }
      }
    } else if (row.type === 'system') {
      entries.push({kind:'system',time,name:row.subtype,value:row.content || row.compactMetadata || ''});
    }
  }
  return entries;
}

function displayValue(value, target) {
  if (Array.isArray(value)) {
    for (const block of value) {
      if (block?.type === 'image' && /^image\/(png|jpeg|webp|gif|avif)$/.test(block.source?.media_type) && block.source?.type === 'base64') {
        const image = element('img',undefined,'tool-image');
        image.alt = '工具返回图片';
        image.src = 'data:'+block.source.media_type+';base64,'+block.source.data;
        target.append(image);
      } else displayValue(block?.type === 'text' ? block.text : block,target);
    }
    return;
  }
  const text = typeof value === 'string' ? value : JSON.stringify(value,null,2) ?? '';
  target.append(element('pre',text || '（空）'));
}

function searchable(event) {
  if (typeof event.value === 'string') return event.value;
  if (Array.isArray(event.value)) return event.value.filter(x => x?.type === 'text').map(x => x.text).join(' ');
  return JSON.stringify(event.value) ?? '';
}

function traceDetails(event, number) {
  const details = element('details',undefined,'event');
  const summary = element('summary');
  summary.append(element('span',eventKinds[event.kind] || event.kind,'type'));
  const stamp = event.time ? event.time.slice(11,19) : '';
  const brief = event.name || searchable(event).replace(/\s+/g,' ').slice(0,128);
  summary.append(document.createTextNode([number,stamp,brief,event.error?'工具返回错误':''].filter(Boolean).join(' · ')));
  details.append(summary);
  details.addEventListener('toggle',() => {
    if (!details.open || details.childElementCount > 1) return;
    if (event.id) details.append(element('small',event.id));
    displayValue(event.value,details);
  });
  return details;
}

async function showTrace(task, body, version) {
  const native = task.traces.map(path => findFile(task,path)).filter(Boolean);
  const raw = task.files.filter(f => f[0].endsWith('/actor-stream.jsonl'));
  const downloads = element('div',undefined,'filter');
  for (const file of raw) downloads.append(button('下载流式 JSONL · '+file[0],() => downloadEntry(task,file)));
  for (const file of native.filter(f => f[0].includes('/trace/'))) downloads.append(button('下载原生会话 JSONL · '+file[0],() => downloadEntry(task,file)));
  const loading = element('p','正在解包原生会话…','hint');
  body.append(downloads,loading);
  try {
    if (!traceCache || traceCache.task !== task) {
      const pages = await Promise.all(native.map(f => readText(task,f)));
      if (version !== epoch) return;
      traceCache = {task,events:pages.flatMap(readEvents)};
    }
    if (version !== epoch) return;
    loading.remove();
    const events = traceCache.events;
    const filter = element('select');
    filter.setAttribute('aria-label','轨迹类型');
    for (const [value,label] of [['all','全部轨迹'],...Object.entries(eventKinds)]) {
      const entry = element('option',label);
      entry.value = value;
      filter.append(entry);
    }
    const q = element('input');
    q.type = 'search';
    q.placeholder = '搜索工具名、输入、返回或对话';
    q.setAttribute('aria-label',q.placeholder);
    const controls = element('div',undefined,'filter');
    controls.append(filter,q);
    const list = element('div');
    body.append(controls,list);
    const draw = (page = 0) => {
      const query = q.value.trim().toLowerCase();
      const chosen = events.map((event,i) => [event,i+1]).filter(([event]) =>
        (filter.value === 'all' || event.kind === filter.value) &&
        (!query || [event.name,event.id,searchable(event)].join(' ').toLowerCase().includes(query)));
      list.replaceChildren(element('p',chosen.length+' / '+events.length+' 条记录 · 时间为 UTC','hint'));
      for (const [event,i] of chosen.slice(page*32,(page+1)*32)) list.append(traceDetails(event,i));
      pagination(list,page,Math.ceil(chosen.length/32),draw);
    };
    q.addEventListener('input',() => draw());
    filter.addEventListener('change',() => draw());
    draw();
  } catch (error) { loading.textContent = error.message; reportError(error); }
}

for (const task of index.tasks) {
  const control = button(task.id,() => showTask(task));
  control.dataset.task = task.id;
  control.append(element('span',labels[task.status] || task.status,task.status === 'success'?'badge ok':'badge'));
  nav.append(control);
}
showTask(index.tasks[0]);
const packStatus = document.querySelector('#pack-status');
const packInput = document.querySelector('#pack-input');
const completeSize = Number(index.total);
packStatus.textContent = '题单已就绪，浏览器正在载入内嵌内容。也可选择磁盘上的同一个 HTML，直接按需读取。';

function packReady() {
  hasFooter = true;
  if (!selectedPackage) packStatus.textContent = '完整离线包已载入 · ' + prettySize(completeSize);
}

document.addEventListener('DOMContentLoaded', () => {
  if (!hasFooter && !selectedPackage) {
    packStatus.textContent = '当前页面未读到文件尾。若正在使用预览，请下载完整 HTML 后直接打开，或用右侧按钮选择本地文件。';
  }
});

packInput.addEventListener('change',async () => {
  const file = packInput.files[0];
  if (!file) return;
  const header = await file.slice(0,2048).text();
  if (file.size !== completeSize || !header.includes('v2w-bytepack-v2')) {
    packStatus.textContent = '请选择完整下载的 '+current.id+'.html（'+completeSize.toLocaleString('en-US')+' 字节）。';
    return;
  }
  selectedPackage = file;
  chunkCache.clear();
  traceCache = undefined;
  packStatus.textContent = '正在从本地文件按需读取 · ' + file.name;
  showTask(current);
});
