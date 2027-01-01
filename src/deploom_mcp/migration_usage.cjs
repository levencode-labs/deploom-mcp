// Pinned host TypeScript parses strings. Project files/modules are never executed.
'use strict';
const fs=require('node:fs');
const ts=require(process.argv[2]);
const input=process.argv[3];
if(fs.statSync(input).size>2*1024*1024)throw Error('USAGE_INPUT_TOO_LARGE');
const payload=JSON.parse(fs.readFileSync(input,'utf8'));
if(!Array.isArray(payload.files)||payload.files.length>256||!Array.isArray(payload.packages))throw Error('INVALID_USAGE_INPUT');
const targets=new Set(payload.packages),observations=[],prioritized=new Map();
const esmSourceOptions={languageVersion:ts.ScriptTarget.Latest,impliedNodeFormat:ts.ModuleKind.ESNext,
 setExternalModuleIndicator:ts.getSetExternalModuleIndicator({moduleDetection:ts.ModuleDetectionKind.Auto})};
const counts=new Map();
const directLimits={perPackage:16,total:48};
// Only indirect JSX rows can use the extra four slots per inspected package.
// Syntax cache and ordinary usage scans retain their original budgets.
const observationLimits=payload.jsx?{perPackage:20,total:60}:directLimits;
let parseErrors=0,dynamicLoads=0,aliasLoads=0,dynamicConfigs=0,omittedObservations=0,omittedSymbols=0,unresolvedAliases=0;
function targetOf(specifier){
 const parts=specifier.split('/');
 const name=parts.slice(0,specifier.startsWith('@')?2:1).join('/');
 return targets.has(name)?name:null;
}
function literal(node){return node&&(ts.isStringLiteral(node)||ts.isNoSubstitutionTemplateLiteral(node))?node.text:null;}
function importedNames(bindings){
 const names=bindings?.elements?.filter(element=>!element.isTypeOnly&&!element.dotDotDotToken
  &&(!payload.jsx||ts.isIdentifier(element.propertyName||element.name)))
  .map(element=>(element.propertyName||element.name).text).filter(name=>typeof name==='string')||[];
 const selected=names.filter(name=>name.length<=80).slice(0,12);
 omittedSymbols+=names.length-selected.length;
 return selected;
}
function nameOf(node){return ts.isIdentifier(node)||ts.isStringLiteral(node)?node.text:null;}
function propertyPath(node){
 const parts=[];let current=node;
 while(current&&!ts.isSourceFile(current)){
  if(ts.isPropertyAssignment(current)){const part=nameOf(current.name);if(part===null)return null;parts.unshift(part);}
  if(ts.isCallExpression(current))return {parts,call:current};
  if(ts.isArrowFunction(current)||ts.isFunctionExpression(current))return null;
  current=current.parent;
 }
 return null;
}
// Collect only lexical edges between already sampled files. A shorthand must
// have one owner in the discovery inventory, even when a sibling was skipped.
const paths=require('node:path').posix;
const owners=new Map(),edges=new Map(),pending=[],reviewSites=[];
if(payload.jsx)for(const file of payload.files){
 for(const name of file.moduleNames||[])owners.set(name,owners.has(name)?null:file.path);
}
function reference(file,specifier,name){
 if(!specifier||name.length>80||!specifier.match(/^[\w.@/-]{1,240}$/))return null;
 const packageName=targetOf(specifier);
 if(packageName)return {packageName,name};
 if(!/^\.{1,2}\//.test(specifier))return null;
 const relative=paths.join(paths.dirname(file.path),specifier);
 const path=owners.get(relative);
 return path?{path,name}:null;
}
function trace(edge,props){
 const seen=new Set(),via=[];
 while(edge?.path){
  if(via.length>=4||seen.has(edge.path))return null;
  seen.add(edge.path);
  const link=edges.get(edge.path)?.get(edge.name);
  if(!link)return null;
  if(link.forwarded)props=props.filter(key=>link.forwarded.has(key));
  via.push(link.step);
  edge=link.next;
 }
 if(!edge?.packageName||!via.length)return null;
 return {packageName:edge.packageName,component:edge.name,props,via:via.reverse()};
}
function attributes(node){
 const attrs=node.attributes.properties;
 const keys=attrs.filter(ts.isJsxAttribute).map(a=>nameOf(a.name));
 const props=keys.filter(k=>k&&k.length<=80).slice(0,20);
 omittedSymbols+=keys.length-props.length;
 return {props,spread:attrs.some(ts.isJsxSpreadAttribute)};
}
function record(file,position,packageName,form,extra,review=false){
  if(file.path.length>512||extra.specifier?.length>240){omittedObservations++;return;}
  const priority=payload.priority?.[packageName];
  const important=Array.isArray(priority)&&priority.some(({specifier,symbols,config})=>config
   ?form===config[0]&&extra.value===config[1]
   :!extra.typeOnly&&extra.specifier===specifier&&(!symbols.length||extra.knownImportedSymbols?.some(name=>symbols.includes(name))));
  const preference=important?(payload.directed&&form==='API_CALL'?2:1):0;
  const limits=extra.via?observationLimits:directLimits;
  const packageFull=(counts.get(packageName)||0)>=limits.perPackage;
  if(packageFull||observations.length>=limits.total){
   omittedObservations++;
   // In opt-in inspections, prefer a specific syntax site to a generic
   // call of the same package. Preserve imports, JSX and all existing limits.
   let replace=review?observations.findLastIndex(row=>row.package===packageName&&row.form==='API_CALL'):-1;
   for(let rank=0;rank<preference&&replace<0;rank++)
    replace=observations.findLastIndex(row=>prioritized.get(row)===rank&&(!packageFull||row.package===packageName));
   if(replace===-1)return;
   const [removed]=observations.splice(replace,1);
   prioritized.delete(removed);
   counts.set(removed.package,counts.get(removed.package)-1);
  }
  counts.set(packageName,(counts.get(packageName)||0)+1);
  const observation={path:file.path,line:position.line+1,column:position.character+1,package:packageName,form,
   authority:'OBSERVED_SYNTAX_ONLY',semanticApplicability:'UNKNOWN',...extra};
  observations.push(observation);
  prioritized.set(observation,preference);
 }
for(const file of payload.files){
 const ext=file.path.toLowerCase();
 const kind=ext.endsWith('.tsx')?ts.ScriptKind.TSX:ext.endsWith('.jsx')?ts.ScriptKind.JSX:/\.(?:[cm]?ts)$/.test(ext)?ts.ScriptKind.TS:ts.ScriptKind.JS;
 const sourceOptions=/\.(?:mjs|mts)$/.test(ext)?esmSourceOptions:ts.ScriptTarget.Latest;
 const source=ext.endsWith('.json')?ts.parseJsonText(file.path,file.text):ts.createSourceFile(file.path,file.text,sourceOptions,true,kind);
 if(source.parseDiagnostics.length){parseErrors+=source.parseDiagnostics.length;continue;}
 const viteConfigNames=new Map(),moduleBindings=new Map(),namedBindings=new Map();
 let checker;
 function localSymbol(node){
  if(!checker){
   // An in-memory host bounds lookup to this one already-parsed file.
   const options={allowJs:true,noResolve:true,noLib:true,types:[],target:ts.ScriptTarget.Latest};
   const host={
    getSourceFile:name=>name===file.path?source:undefined,
    getDefaultLibFileName:()=>'',getCurrentDirectory:()=>'',getCanonicalFileName:name=>name,
    fileExists:name=>name===file.path,readFile:()=>undefined,useCaseSensitiveFileNames:()=>true,
    writeFile:()=>{throw Error('READ_ONLY_SYNTAX_ANALYSIS');},getNewLine:()=>'\n',
   };
   checker=ts.createProgram([file.path],options,host).getTypeChecker();
  }
  if(isLocalExportReference(node))return checker.getExportSpecifierLocalTargetSymbol(node.parent);
  if(ts.isShorthandPropertyAssignment(node.parent)&&node.parent.name===node)
   return checker.getShorthandAssignmentValueSymbol(node.parent);
  return checker.getSymbolAtLocation(node);
 }
 if(/(?:^|\/)tsconfig(?:\.[a-z0-9_-]+)*\.json$/i.test(file.path)){
  function aliases(node){
   if(ts.isPropertyAssignment(node)&&['paths','baseUrl','extends'].includes(nameOf(node.name)))unresolvedAliases++;
   ts.forEachChild(node,aliases);
  }
  aliases(source);
 }
 const assigned=new Set(),memberWrites=new Set();
 let globalRequireAssigned=false;
 function isMember(node){return ts.isPropertyAccessExpression(node)||ts.isElementAccessExpression(node);}
 function outerExpression(node){
  while(ts.isOuterExpression(node.parent))node=node.parent;
  return node;
 }
 function isLocalExportReference(node){
  const entry=node.parent;
  if(!ts.isExportSpecifier(entry)||(entry.propertyName||entry.name)!==node)return false;
  const declaration=entry.parent.parent;
  return !declaration.moduleSpecifier&&!declaration.isTypeOnly&&!entry.isTypeOnly;
 }
 function isValueReference(node){
  return (node.parent.name!==node||ts.isShorthandPropertyAssignment(node.parent))
   &&(ts.isInExpressionContext(node)||ts.isShorthandPropertyAssignment(node.parent));
 }
 function memberName(node){return ts.isPropertyAccessExpression(node)?node.name.text:literal(node.argumentExpression);}
 function checkAssignments(node){
  if(ts.isIdentifier(node)&&ts.isWriteAccess(node)
    &&(node.parent.name!==node||ts.isShorthandPropertyAssignment(node.parent))){
   const symbol=localSymbol(node);
   if(symbol?.declarations?.length)assigned.add(symbol);
   else if(node.text==='require')globalRequireAssigned=true;
  }
  if(isMember(node)){
   const outer=outerExpression(node);
   if(ts.isWriteAccess(outer)||ts.isDeleteExpression(outer.parent))memberWrites.add(node);
  }
  ts.forEachChild(node,checkAssignments);
 }
 // Escaped identifiers can still resolve to the CommonJS loader.
 const mayRequire=file.text.includes('require')||file.text.includes('\\');
 const mayAwaitImport=file.text.includes('import')&&file.text.includes('await');
 if(mayRequire||mayAwaitImport||file.text.includes('import'))checkAssignments(source);
 function isDynamicImport(node){return ts.isCallExpression(node)&&node.expression.kind===ts.SyntaxKind.ImportKeyword;}
 function isUnshadowedRequire(node){
  return ts.isCallExpression(node)&&ts.isIdentifier(node.expression)&&node.expression.text==='require'
   &&!localSymbol(node.expression)?.declarations?.length;
 }
 function moduleBinding(expression){
  // shortcut: lexical aliases only, use control-flow analysis for indirect loads or mutable aliases.
  let stable=true,ordered=true;
  for(let hops=0;expression&&hops<32;hops++){
   expression=ts.skipOuterExpressions(expression);
   const awaited=ts.isAwaitExpression(expression)?ts.skipOuterExpressions(expression.expression):null;
   const imported=awaited!==null&&isDynamicImport(awaited);
   if(imported||(!globalRequireAssigned&&isUnshadowedRequire(expression)&&expression.arguments.length===1)){
    const call=imported?awaited:expression;
    const specifier=literal(call.arguments[0]),packageName=specifier&&targetOf(specifier);
    return packageName&&(ordered||imported)?{call,packageName,specifier,stable:stable&&ordered,imported}:null;
   }
   if(!ts.isIdentifier(expression))break;
   const symbol=localSymbol(expression);
   // TypeScript may attach an expando declaration to a JS variable with a member write.
   const declarations=symbol?.declarations?.filter(ts.isVariableDeclaration);
   const declaration=declarations?.length===1?declarations[0]:null;
   if(!declaration)break;
   ordered&&=declaration.getEnd()<=expression.getStart(source);
   stable&&=!assigned.has(symbol);
   expression=declaration.initializer;
  }
  return null;
 }
 // Loads of the same form and specifier can share the same export object.
 function moduleKey(binding){return (binding.imported?'import:':'require:')+binding.specifier;}
 const modifiedModules=new Set();
 for(const member of memberWrites){
  let receiver=ts.skipOuterExpressions(member.expression);
  const binding=moduleBinding(receiver);
  if(binding)modifiedModules.add(moduleKey(binding));
  else if(mayAwaitImport&&isMember(receiver)){
   while(isMember(receiver))receiver=ts.skipOuterExpressions(receiver.expression);
   const root=moduleBinding(receiver);
   if(root?.imported)modifiedModules.add(moduleKey(root));
  }
 }
 function destructuredSymbols(pattern){
  const elements=pattern.elements.filter(element=>ts.isIdentifier(element.name)
   &&!element.initializer&&!element.dotDotDotToken);
  const names=elements.filter(element=>{
   const symbol=localSymbol(element.name);
   return symbol?.declarations?.length===1&&!assigned.has(symbol);
  }).map(element=>nameOf(element.propertyName||element.name)).filter(name=>name!==null);
  if(names.length!==pattern.elements.length)aliasLoads++;
  const selected=names.filter(name=>name.length<=80).slice(0,12);
  omittedSymbols+=names.length-selected.length;
  return selected;
 }
 function importUseNames(value,binding){
  const parent=value.parent;
  if(isMember(parent)&&parent.expression===value)return bindingNames(parent,binding);
  if(ts.isVariableDeclaration(parent)&&parent.initializer===value){
   if(ts.isObjectBindingPattern(parent.name))return bindingNames(parent,binding);
   if(ts.isIdentifier(parent.name)&&binding.stable&&!parent.parent.parent.modifiers?.some(
     modifier=>modifier.kind===ts.SyntaxKind.ExportKeyword))return [];
  }
  if(!isIgnoredLoad(value))aliasLoads++;
  return [];
 }
 function isIgnoredLoad(value){return ts.isExpressionStatement(value.parent)||ts.isVoidExpression(value.parent);}
 function awaitedImportNames(node,binding){
  const call=outerExpression(node);
  if(ts.isAwaitExpression(call.parent))return importUseNames(outerExpression(call.parent),binding);
  if(!isIgnoredLoad(call))aliasLoads++;
  return [];
 }
 function bindingNames(node,binding){
  if(!binding.stable||modifiedModules.has(moduleKey(binding))){
   aliasLoads++;
   return [];
  }
  if(isMember(node)){
   const name=memberName(node);
   if(name&&name.length<=80)return [name];
   if(name===null)aliasLoads++;
  }
  if(ts.isVariableDeclaration(node)&&ts.isObjectBindingPattern(node.name))return destructuredSymbols(node.name);
  return [];
 }
 function byteSpan(node){
  return [node.getStart(source),node.getEnd()].map(offset=>Buffer.byteLength(file.text.slice(0,offset)));
 }
 function isCommonJSBinding(identifier){
  localSymbol(identifier);
  // getSymbolAtLocation sees the synthetic property assignment even with a lexical shadow.
  const binding=checker.resolveName(identifier.text,identifier,ts.SymbolFlags.Value,true);
  return !binding?.declarations?.some(node=>!ts.isIdentifier(node)||!isMember(node.parent)||node.parent.expression!==node);
 }
 function commonJSExportOwner(node){
  if(isMember(node)&&memberName(node)==='exports'&&ts.isIdentifier(node.expression)
     &&node.expression.text==='module'&&isCommonJSBinding(node.expression))return node.expression;
  return null;
 }
 function isViteConfigCall(node){
  const expression=node.expression;
  if(!ts.isIdentifier(expression))return false;
  const imported=viteConfigNames.get(expression.text);
  return !!imported&&imported===localSymbol(expression);
 }
 function add(node,packageName,form,extra={}){
  record(file,source.getLineAndCharacterOfPosition(node.getStart(source)),packageName,form,extra);
 }
 for(const [packageName,keys] of Object.entries(file.configKeys||{})){
  add(source,packageName,'CONFIG_FILE');
  const jest=packageName==='jest';
  const coveredCommonJS=new Set();
  let jestEnvironment;
  function observeEnvironment(node,initializer,shape){
   const value=literal(initializer);
   if(value===null)dynamicConfigs++;
   jestEnvironment={node,extra:{key:'testEnvironment',configShape:shape,value:value==='jsdom'?'jsdom':'UNCONFIRMED'}};
  }
  function visitConfig(node,shape,prefix=[]){
   if(!ts.isObjectLiteralExpression(node))return;
   const seen=new Set();
   for(const property of node.properties){
    if(!ts.isPropertyAssignment(property)||nameOf(property.name)===null){dynamicConfigs++;continue;}
    const part=nameOf(property.name);
    if(part.includes('.'))continue;
    const path=[...prefix,part],key=path.join('.');
    if(seen.has(part)||((packageName==='typescript'||packageName==='react')&&key==='extends')||(jest&&part==='__proto__'))dynamicConfigs++;
    seen.add(part);
    if(keys.includes(key)){
     if(jest&&key==='testEnvironment')observeEnvironment(property,property.initializer,shape);
     else if(packageName==='react'&&key==='compilerOptions.jsx'){
      if(literal(property.initializer)==='react')add(property,packageName,'REACT_JSX_MODE',{key,value:'react',configShape:shape});
     }else add(property,packageName,'CONFIG_KEY',{key,configShape:shape});
    }
    if(keys.some(selector=>selector.startsWith(key+'.'))){
     if(ts.isObjectLiteralExpression(property.initializer))visitConfig(property.initializer,shape,path);
     else dynamicConfigs++;
    }
   }
  }
  if(!keys.length)continue;
  let explicitConfigs=0,directCommonJSObject=false;
  for(const statement of source.statements){
   let expression=statement.expression;
   if(ts.isExpressionStatement(statement)&&ts.isBinaryExpression(expression)
     &&expression.operatorToken.kind===ts.SyntaxKind.EqualsToken){
    const owner=jest||ts.isPropertyAccessExpression(expression.left)?commonJSExportOwner(expression.left):null;
    if(owner){
     coveredCommonJS.add(owner);
     directCommonJSObject=ts.isObjectLiteralExpression(expression.right);
     expression=expression.right;
    }else{
     if(jest&&directCommonJSObject&&isMember(expression.left)&&memberName(expression.left)==='testEnvironment'){
      const owner=commonJSExportOwner(expression.left.expression);
      if(owner){
       coveredCommonJS.add(owner);
       observeEnvironment(expression.left,expression.right,'DIRECT_OBJECT');
      }
     }
     continue;
    }
   }else if(!ext.endsWith('.json')&&!ts.isExportAssignment(statement))continue;
   if(!expression)continue;
   if(++explicitConfigs>1)dynamicConfigs++;
   const shape=ts.isCallExpression(expression)?'CALL_ARGUMENT':'DIRECT_OBJECT';
   if(shape==='CALL_ARGUMENT'){dynamicConfigs++;expression=expression.arguments[0];}
   if(expression&&ts.isObjectLiteralExpression(expression))visitConfig(expression,shape);
   else dynamicConfigs++;
  }
  if(jest&&!ext.endsWith('.json')){
   // Unhandled references can write, alias, or pass the exported object to a caller.
   function checkExportReferences(node){
    if(ts.isIdentifier(node)&&!coveredCommonJS.has(node)&&isValueReference(node)){
     if((node.text==='module'||node.text==='exports')&&isCommonJSBinding(node))dynamicConfigs++;
     if(node.text==='eval'&&!localSymbol(node)?.declarations?.length)dynamicConfigs++;
    }
    ts.forEachChild(node,checkExportReferences);
   }
   checkExportReferences(source);
  }
  if(jestEnvironment)add(jestEnvironment.node,packageName,'CONFIG_KEY',jestEnvironment.extra);
 }
 for(const statement of source.statements){
  if(ts.isImportDeclaration(statement)&&!statement.importClause?.isTypeOnly){
   const specifier=literal(statement.moduleSpecifier),packageName=specifier&&targetOf(specifier);
   if(packageName){
    const clause=statement.importClause;
    const namespace=clause?.namedBindings;
    for(const binding of [clause?.name,namespace&&ts.isNamespaceImport(namespace)?namespace.name:null]){
     if(binding){
      const symbol=localSymbol(binding);
      if(symbol)moduleBindings.set(symbol,{packageName,specifier});
     }
    }
    if(namespace&&ts.isNamedImports(namespace))for(const element of namespace.elements){
     if(!element.isTypeOnly){
      const symbol=localSymbol(element.name);
      if(symbol&&(!payload.jsx||ts.isIdentifier(element.propertyName||element.name)))
       namedBindings.set(symbol,{packageName,specifier,name:(element.propertyName||element.name).text});
     }
    }
   }
  }
  if(targets.has('vite')&&ts.isImportDeclaration(statement)&&!statement.importClause?.isTypeOnly
    &&ts.isStringLiteral(statement.moduleSpecifier)&&statement.moduleSpecifier.text==='vite'){
   const bindings=statement.importClause?.namedBindings;
   if(bindings&&ts.isNamedImports(bindings))for(const element of bindings.elements)
    if(!element.isTypeOnly&&(element.propertyName||element.name).text==='defineConfig')
     viteConfigNames.set(element.name.text,localSymbol(element.name));
  }
 }
 // A local name is usable only through its actual import declaration.
 function importedReference(id){
  const symbol=localSymbol(id);
  if(!symbol||assigned.has(symbol)||symbol.declarations?.length!==1)return null;
  const item=symbol.declarations[0];
  if(!ts.isImportSpecifier(item)||item.isTypeOnly||item.parent.parent.isTypeOnly)return null;
  const original=item.propertyName||item.name;
  if(!ts.isIdentifier(original))return null;
  const specifier=literal(item.parent.parent.parent.moduleSpecifier);
  return reference(file,specifier,original.text);
 }
 if(payload.jsx&&file.path.length<=512){
  const exports=new Map();
  edges.set(file.path,exports);
  function register(name,node,next,kind,forwarded){
   const line=source.getLineAndCharacterOfPosition(node.getStart(source)).line+1;
   const step={path:file.path,line,kind};
   exports.set(name,exports.has(name)||!next?null:{next,step,forwarded});
  }
  for(const statement of source.statements){
   if(!ts.isExportDeclaration(statement)||statement.isTypeOnly
      ||!statement.exportClause||!ts.isNamedExports(statement.exportClause))continue;
   for(const item of statement.exportClause.elements){
    const original=item.propertyName||item.name;
    if(item.isTypeOnly||!ts.isIdentifier(original)||!ts.isIdentifier(item.name))continue;
    const edge=statement.moduleSpecifier
     ?reference(file,literal(statement.moduleSpecifier),original.text)
     :importedReference(original);
    register(item.name.text,item,edge,'REEXPORT');
   }
  }
  // Only a named, immutable export whose entire body is a single JSX return.
  // Never infer prop flow through an expression, rename, default or spread.
  function wrapper(name,fn){
   if(!ts.isIdentifier(name)||fn.asteriskToken||fn.modifiers?.some(m=>m.kind===ts.SyntaxKind.AsyncKeyword)
      ||fn.parameters.length>1||!fn.body||assigned.has(localSymbol(name)))return;
   let body=fn.body;
   if(ts.isBlock(body)){
    if(body.statements.length!==1||!ts.isReturnStatement(body.statements[0]))return;
    body=body.statements[0].expression;
   }
   if(!body)return;
   body=ts.skipParentheses(body);
   if(ts.isJsxElement(body)&&body.children.length===0)body=body.openingElement;
   if(!(ts.isJsxSelfClosingElement(body)||ts.isJsxOpeningElement(body))
      ||!ts.isIdentifier(body.tagName)||/^[a-z]/.test(body.tagName.text)
      ||body.attributes.properties.some(ts.isJsxSpreadAttribute))return;
   const next=importedReference(body.tagName);
   if(!next)return;
   const param=fn.parameters[0];
   if(param&&(param.dotDotDotToken||param.initializer))return;
   const binding=param?.name,forwarded=new Set(),seen=new Set();
   for(const prop of body.attributes.properties){
    if(!ts.isIdentifier(prop.name)||seen.has(prop.name.text))return;
    const key=prop.name.text;
    seen.add(key);
    const value=prop.initializer?.expression;
    if(!value||!binding||key==='ref'||key==='key'||key==='children')continue;
    if(ts.isIdentifier(binding)&&ts.isPropertyAccessExpression(value)&&!value.questionDotToken
       &&ts.isIdentifier(value.expression)&&value.name.text===key
       &&localSymbol(value.expression)===localSymbol(binding))forwarded.add(key);
    if(ts.isObjectBindingPattern(binding)&&ts.isIdentifier(value)&&value.text===key){
     const match=binding.elements.find(e=>ts.isIdentifier(e.name)&&e.name.text===key);
     if(match&&!match.dotDotDotToken&&!match.initializer&&!match.propertyName
        &&localSymbol(match.name)===localSymbol(value))forwarded.add(key);
    }
   }
   register(name.text,body,next,'WRAPPER',forwarded);
  }
  for(const statement of source.statements){
   if(!statement.modifiers?.some(m=>m.kind===ts.SyntaxKind.ExportKeyword)
      ||statement.modifiers.some(m=>m.kind===ts.SyntaxKind.DefaultKeyword))continue;
   if(ts.isFunctionDeclaration(statement)&&statement.name)wrapper(statement.name,statement);
   if(ts.isVariableStatement(statement)&&(statement.declarationList.flags&ts.NodeFlags.Const)){
    for(const item of statement.declarationList.declarations){
     if(item.initializer&&ts.isArrowFunction(item.initializer))wrapper(item.name,item.initializer);
    }
   }
  }
 }
 // These patterns are lexical review sites only. Reuse this file's bound
 // symbols and visit each callback body once as part of the ordinary walk.
 const configs=new Set(),pages=new Set();
 const queryPackage='@tanstack/react-query',playwrightPackage='@playwright/test';
 const reviewEnabled=payload.jsx&&[queryPackage,playwrightPackage,'axios'].some(p=>targets.has(p));
 function ref(node){
  if(!node||!ts.isIdentifier(node))return;
  const symbol=localSymbol(node);
  if(symbol?.declarations?.length===1&&!assigned.has(symbol))return symbol;
 }
 function imported(node,pkg,name){
  const symbol=ref(node);
  if(!symbol)return false;
  if(name==='default')return ts.isImportClause(symbol.declarations[0])&&moduleBindings.get(symbol)?.specifier===pkg;
  const binding=namedBindings.get(symbol);
  return binding?.specifier===pkg&&binding.name===name;
 }
 function prop(node,name){
  return ts.isPropertyAccessExpression(node)&&!node.questionDotToken&&node.name.text===name;
 }
 function initializer(node){
  const declaration=ref(node)?.declarations[0];
  if(declaration&&ts.isVariableDeclaration(declaration)&&(declaration.parent.flags&ts.NodeFlags.Const)
     &&declaration.end<=node.pos)return declaration.initializer;
 }
 function parameter(callback){
  if(!callback||!(ts.isArrowFunction(callback)||ts.isFunctionExpression(callback)))return;
  const first=callback.parameters[0];
  if(first&&!first.dotDotDotToken&&!first.initializer)return first.name;
 }
 function reviewSite(node,pkg,form){
  if(reviewSites.filter(site=>site.pkg===pkg).length>=8){omittedObservations++;return;}
  reviewSites.push({file,position:source.getLineAndCharacterOfPosition(node.getStart(source)),pkg,form});
 }
 function review(node){
  if(ts.isBinaryExpression(node)&&node.operatorToken.kind===ts.SyntaxKind.EqualsToken&&
     prop(node.left,'headers')&&ts.isObjectLiteralExpression(node.right)&&configs.has(ref(node.left.expression)))
   reviewSite(node,'axios','REPLACE_REQUEST_HEADERS');
  if(!ts.isCallExpression(node)||node.questionDotToken)return;
  const fn=node.expression,args=node.arguments;
  if(targets.has(queryPackage)&&args.length>=2&&ts.isArrayLiteralExpression(args[0])){
   const client=prop(fn,'fetchQuery')&&initializer(fn.expression);
   if(imported(fn,queryPackage,'useQuery')||
      (client&&ts.isNewExpression(client)&&imported(client.expression,queryPackage,'QueryClient')))
    reviewSite(node,queryPackage,'POSITIONAL_ARRAY_KEY');
  }
  if(targets.has('axios')&&prop(fn,'use')&&prop(fn.expression,'request')&&prop(fn.expression.expression,'interceptors')){
   const owner=fn.expression.expression.expression,init=initializer(owner);
   if(imported(owner,'axios','default')||
      (init&&ts.isCallExpression(init)&&!init.questionDotToken&&prop(init.expression,'create')&&
       imported(init.expression.expression,'axios','default'))){
    const symbol=ref(parameter(args[0]));
    if(symbol)configs.add(symbol);
   }
  }
  if(targets.has(playwrightPackage)&&imported(fn,playwrightPackage,'test')){
   const binding=parameter(args.at(-1));
   if(binding&&ts.isObjectBindingPattern(binding)){
    for(const entry of binding.elements){
     if(entry.dotDotDotToken||entry.initializer||(entry.propertyName||entry.name).text!=='page')continue;
     const symbol=ref(entry.name);
     if(symbol)pages.add(symbol);
    }
   }
  }
  if(prop(fn,'snapshot')&&prop(fn.expression,'accessibility')&&pages.has(ref(fn.expression.expression)))
   reviewSite(node,playwrightPackage,'PAGE_ACCESSIBILITY_SNAPSHOT');
 }
 let localReexport=false;
 function visit(node){
  if(reviewEnabled)review(node);
  if(payload.jsx&&(ts.isJsxSelfClosingElement(node)||ts.isJsxOpeningElement(node))){
   const tag=node.tagName;
   const member=ts.isPropertyAccessExpression(tag);
   const id=member?tag.expression:tag;
   if(ts.isIdentifier(id)&&(member||!(/^[a-z]/).test(id.text))){
    const symbol=localSymbol(id);
    const binding=!assigned.has(symbol)&&(moduleBindings.get(symbol)||(!member&&namedBindings.get(symbol)));
    if(binding){
     const component=member?tag.name.text:binding.name||'default';
     if(component.length<=80)add(node,binding.packageName,'JSX_COMPONENT',
      {specifier:binding.specifier,component,...attributes(node)});
     else omittedSymbols++;
    }else if(!member&&symbol?.declarations?.some(ts.isImportSpecifier)){
     const edge=importedReference(id);
     if(!edge?.path||pending.length>=256)aliasLoads++;
     else pending.push({file,edge,position:source.getLineAndCharacterOfPosition(node.getStart(source)),
                        attrs:attributes(node)});
    }
   }
  }
  if(targets.has('react-dom')&&ts.isIdentifier(node)
     &&(isLocalExportReference(node)||ts.isExportAssignment(node.parent))){
   const symbol=localSymbol(node),binding=namedBindings.get(symbol)||moduleBindings.get(symbol);
   if(binding?.specifier==='react-dom'&&(!binding.name||binding.name==='render'))
    localReexport=true;
  }
  if(ts.isImportDeclaration(node)||ts.isExportDeclaration(node)){
   const specifier=literal(node.moduleSpecifier),packageName=specifier&&targetOf(specifier);
   if(packageName){
    const isImport=ts.isImportDeclaration(node);
    const bindings=isImport?node.importClause?.namedBindings:node.exportClause;
    const names=importedNames(bindings);
    const clause=isImport?node.importClause:null;
    const typeOnly=!!((isImport?clause?.isTypeOnly:node.isTypeOnly)
     ||(!clause?.name&&bindings?.elements?.length&&bindings.elements.every(element=>element.isTypeOnly)));
    let editable;
    if(!node.attributes&&packageName==='@testing-library/jest-dom'&&isImport&&!clause)
     editable={specifierSpan:byteSpan(node.moduleSpecifier)};
    if(!node.attributes&&packageName==='date-fns'&&clause?.name&&!clause.namedBindings&&!clause.isTypeOnly)
     editable={specifierSpan:byteSpan(node.moduleSpecifier),defaultSpan:byteSpan(clause.name)};
    add(node,packageName,isImport?(clause?.name?'DEFAULT_IMPORT':'MODULE_IMPORT'):'MODULE_REEXPORT',
     {specifier,typeOnly,knownImportedSymbols:names,executionOrUseProven:false,
      ...(editable?{editable}:{})});
   }
  }
  if(ts.isImportEqualsDeclaration(node)&&ts.isExternalModuleReference(node.moduleReference)){
   const specifier=literal(node.moduleReference.expression),packageName=specifier&&targetOf(specifier);
   if(packageName)add(node,packageName,'IMPORT_EQUALS_REQUIRE',{specifier,typeOnly:!!node.isTypeOnly,executionOrUseProven:false});
  }
  if(isMember(node)&&ts.isIdentifier(node.expression)){
   const imported=moduleBindings.size?moduleBindings.get(localSymbol(node.expression)):null;
   const symbol=memberName(node);
   if(imported&&symbol&&symbol.length<=80)
    add(node,imported.packageName,'IMPORTED_MEMBER_ACCESS',{specifier:imported.specifier,knownImportedSymbols:[symbol],executionOrUseProven:false});
  }
  const initializer=isMember(node)?node.expression
   :ts.isVariableDeclaration(node)&&ts.isObjectBindingPattern(node.name)?node.initializer:null;
  if(mayAwaitImport&&ts.isIdentifier(node)
    &&(isValueReference(node)||isLocalExportReference(node)||ts.isExportAssignment(node.parent))){
   const binding=moduleBinding(node);
   if(binding?.imported){
    const value=outerExpression(node);
    const names=importUseNames(value,binding);
    if(names.length)add(value.parent,binding.packageName,isMember(value.parent)?'IMPORTED_MEMBER_ACCESS':'IMPORTED_DESTRUCTURE',
     {specifier:binding.specifier,knownImportedSymbols:names,bindingOrRuntimeResolution:'UNKNOWN'});
   }
  }
  if(mayRequire&&initializer){
   const binding=moduleBinding(initializer);
   if(binding&&!binding.imported&&binding.call!==initializer){
    const names=bindingNames(node,binding);
    if(names.length)add(node,binding.packageName,isMember(node)?'REQUIRED_MEMBER_ACCESS':'REQUIRED_DESTRUCTURE',
     {specifier:binding.specifier,knownImportedSymbols:names,bindingOrRuntimeResolution:'UNKNOWN'});
   }
  }
  if(ts.isCallExpression(node)){
   const callee=ts.skipOuterExpressions(node.expression);
   let api;
   if(ts.isIdentifier(callee)){
    let target=callee,stable=true;
    for(let hops=0;hops<32&&ts.isIdentifier(target);hops++){
     const current=localSymbol(target);
     stable&&=!assigned.has(current);
     if(namedBindings.has(current)){
      if(stable)api=namedBindings.get(current);else aliasLoads++;
      break;
     }
     const declaration=current?.declarations?.length===1?current.declarations[0]:null;
     if(!declaration||!ts.isVariableDeclaration(declaration)||!declaration.initializer)break;
     stable&&=declaration.getEnd()<=callee.getStart(source);
     target=ts.skipOuterExpressions(declaration.initializer);
    }
    const symbol=localSymbol(callee);
    if(!api&&!assigned.has(symbol)){
     const declaration=symbol?.declarations?.length===1?symbol.declarations[0]:null;
     if(declaration&&ts.isBindingElement(declaration)&&!declaration.initializer&&!declaration.dotDotDotToken
        &&ts.isObjectBindingPattern(declaration.parent)&&ts.isVariableDeclaration(declaration.parent.parent)){
      const binding=moduleBinding(declaration.parent.parent.initializer);
      const name=nameOf(declaration.propertyName||declaration.name);
      if(binding?.stable&&name&&!modifiedModules.has(moduleKey(binding)))api={...binding,name};
     }
    }
   }else if(isMember(callee)){
    const receiver=ts.skipOuterExpressions(callee.expression),name=memberName(callee);
    const symbol=ts.isIdentifier(receiver)?localSymbol(receiver):null;
    const changed=symbol&&[...memberWrites].some(member=>ts.isIdentifier(member.expression)&&localSymbol(member.expression)===symbol);
    const imported=symbol&&!assigned.has(symbol)&&!changed?moduleBindings.get(symbol):null;
    if(changed&&moduleBindings.has(symbol))aliasLoads++;
    const binding=imported||moduleBinding(receiver);
    if(binding&&name&&(imported||binding.stable&&!modifiedModules.has(moduleKey(binding))))api={...binding,name};
    else if(binding)aliasLoads++;
   }
   if(api&&api.name.length<=80)add(node,api.packageName,'API_CALL',
    {specifier:api.specifier,knownImportedSymbols:[api.name],executionOrUseProven:false,
     ...(api.specifier==='react-dom'&&api.name==='render'?{
      endLine:source.getLineAndCharacterOfPosition(node.getEnd()).line+1,
      directImport:ts.isIdentifier(callee)?namedBindings.has(localSymbol(callee)):
       ts.isIdentifier(callee.expression)&&moduleBindings.has(localSymbol(callee.expression)),
     }:{})});
   const unshadowedRequire=isUnshadowedRequire(node);
   if(unshadowedRequire&&globalRequireAssigned)aliasLoads++;
   const isRequire=unshadowedRequire&&!globalRequireAssigned;
   const isImport=isDynamicImport(node);
   if(isRequire||isImport){
    const specifier=literal(node.arguments[0]);
    if(specifier===null||(!isImport&&node.arguments.length!==1))dynamicLoads++;
    else{
     const packageName=targetOf(specifier);
     if(packageName){
      const parent=node.parent;
      const binding={specifier,stable:true,imported:isImport};
      const names=isRequire?bindingNames(parent,binding):awaitedImportNames(node,binding);
      const editable=isRequire&&packageName==='@testing-library/jest-dom'&&ts.isExpressionStatement(parent)
       ?{specifierSpan:byteSpan(node.arguments[0])}:null;
      add(node,packageName,isImport?'DYNAMIC_IMPORT_LITERAL':'REQUIRE_LITERAL',
       {specifier,knownImportedSymbols:names,bindingOrRuntimeResolution:'UNKNOWN',...(editable?{editable}:{})});
     }
    }
   }
   if(isViteConfigCall(node)){
    const argument=node.arguments[0];if(!argument||!ts.isObjectLiteralExpression(argument))dynamicConfigs++;
    else if(argument.properties.some(p=>ts.isSpreadAssignment(p)))dynamicConfigs++;
   }
  }
  if(targets.has('vite')&&(ts.isSpreadAssignment(node)||ts.isComputedPropertyName(node))){
   let parent=node.parent;
   while(parent&&!ts.isSourceFile(parent)){
    if(ts.isCallExpression(parent)&&isViteConfigCall(parent)){dynamicConfigs++;break;}
    parent=parent.parent;
   }
  }
  if(ts.isPropertyAssignment(node)&&targets.has('vite')){
   const context=propertyPath(node);
   if(context&&isViteConfigCall(context.call)
     &&context.parts[0]==='css'&&(ts.isIdentifier(node.initializer)||ts.isCallExpression(node.initializer)||ts.isPropertyAccessExpression(node.initializer)))dynamicConfigs++;
  }
  if(ts.isVariableDeclaration(node)&&node.initializer&&ts.isIdentifier(node.initializer)&&node.initializer.text==='require'
    &&!localSymbol(node.initializer)?.declarations?.length)aliasLoads++;
  if(ts.isPropertyAssignment(node)&&nameOf(node.name)==='api'&&ts.isStringLiteral(node.initializer)&&targets.has('vite')){
   const context=propertyPath(node);
   if(context&&isViteConfigCall(context.call)
     &&['css.preprocessorOptions.scss.api','css.preprocessorOptions.sass.api'].includes(context.parts.join('.'))){
    const allowed=['legacy','modern','modern-compiler'];
    add(node,'vite','VITE_SASS_API_LITERAL',{value:allowed.includes(node.initializer.text)?node.initializer.text:'OTHER_LITERAL',configEvaluation:'NOT_PERFORMED'});
   }
  }
  ts.forEachChild(node,visit);
 }
 visit(source);
 if(localReexport)for(const row of observations)
  if(row.path===file.path&&row.specifier==='react-dom')row.localReexport=true;
}
// A sampled tsconfig can invalidate attribution even if it came after the code.
if(!unresolvedAliases)for(const {file,position,pkg,form} of reviewSites)
 record(file,position,pkg,form,{executionOrUseProven:false},true);
// Direct observations consume their existing budget first. No additional
// project reads, module resolution or code evaluation are allowed here.
for(const {file,edge,position,attrs} of pending){
 const result=trace(edge,attrs.props);
 if(!result){aliasLoads++;continue;}
 if(attrs.spread)aliasLoads++;
 const {packageName,component,via,props}=result;
 record(file,position,packageName,'JSX_COMPONENT',{component,via,props:attrs.spread?[]:props,spread:attrs.spread});
}
// Only the audited DOM + ES2022 declaration closure is data. No project module or plugin loading.
function bufferProbe({lib,entry}){
 const path=require('node:path');
 const hash=require('node:crypto').createHash('sha256');
 const names=('decorators decorators.legacy dom es2015 es2015.collection es2015.core es2015.generator es2015.iterable '+
  'es2015.promise es2015.proxy es2015.reflect es2015.symbol es2015.symbol.wellknown es2016 es2016.array.include es2016.intl '+
  'es2017 es2017.arraybuffer es2017.date es2017.intl es2017.object es2017.sharedmemory es2017.string es2017.typedarrays '+
  'es2018 es2018.asyncgenerator es2018.asynciterable es2018.intl es2018.promise es2018.regexp es2019 es2019.array '+
  'es2019.intl es2019.object es2019.string es2019.symbol es2020 es2020.bigint es2020.date es2020.intl es2020.number '+
  'es2020.promise es2020.sharedmemory es2020.string es2020.symbol.wellknown es2021 es2021.intl es2021.promise es2021.string '+
  'es2021.weakref es2022 es2022.array es2022.error es2022.intl es2022.object es2022.regexp es2022.string es5')
  .split(' ').map(key=>'lib.'+key+'.d.ts');
 const files=new Map();
 let bytes=0;
 for(const name of names){
  const filename=path.join(lib,name),stat=fs.lstatSync(filename);
  if(!stat.isFile()||(bytes+=stat.size)>2346285)return {reason:'LIB_UNVERIFIED'};
  const raw=fs.readFileSync(filename);
  hash.update(name+'\0').update(raw);
  files.set(name,raw.toString('utf8'));
 }
 if(hash.digest('hex')!=='c25e04b88a7b918f3e192f52fb67ca74e4b83a6cfefc7046b73364e376ee141c')return {reason:'LIB_UNVERIFIED'};
 const name='recipient.ts';
 files.set(name,payload.files.find(file=>file.path===entry).text);
 const host={
  getSourceFile:(key,version)=>files.has(key)?ts.createSourceFile(key,files.get(key),version,true):undefined,
  getDefaultLibFileName:()=>'',getCurrentDirectory:()=>'',getCanonicalFileName:key=>key,
  fileExists:key=>files.has(key),readFile:key=>files.get(key),useCaseSensitiveFileNames:()=>true,
  writeFile:()=>{throw Error('READ_ONLY');},getNewLine:()=>'\n',
 };
 const options={noResolve:true,noLib:true,noEmit:true,types:[],strict:true,
  target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext};
 const program=ts.createProgram([...names,name],options,host);
 const source=program.getSourceFile(name);
 if(source.referencedFiles.length||source.libReferenceDirectives.length||source.typeReferenceDirectives.length||
    source.imports.length||source.parseDiagnostics.length||source.checkJsDirective?.enabled===false||
    source.commentDirectives?.length||program.getGlobalDiagnostics().length)
  return {reason:'UNRESOLVED_SOURCE'};
 const checker=program.getTypeChecker(),locations=[];
 const errors=program.getSemanticDiagnostics(source);
 for(const error of errors){
  if(error.code!==2345||locations.length>=8)return {reason:'OTHER_DIAGNOSTICS'};
  const argument=ts.getTokenAtPosition(source,error.start),call=argument.parent;
  if(!ts.isIdentifier(argument)||!ts.isCallExpression(call))return {reason:'UNSUPPORTED_ARGUMENT'};
  const index=call.arguments.indexOf(argument);
  const parameter=checker.getResolvedSignature(call)?.getParameters()[index];
  const type=checker.getTypeAtLocation(argument);
  const target=parameter&&checker.getTypeOfSymbolAtLocation(parameter,call);
  if(!target?.aliasSymbol?.declarations?.some(d=>d.name?.text==='BufferSource'&&d.getSourceFile().fileName==='lib.dom.d.ts')||
     !type.symbol?.declarations?.some(d=>d.name?.text==='Uint8Array'&&d.getSourceFile().fileName==='lib.es5.d.ts')||
     checker.typeToString(type)!=='Uint8Array<ArrayBufferLike>'||checker.isTypeAssignableTo(type,target))
   return {reason:'UNSUPPORTED_TYPES'};
  const pos=source.getLineAndCharacterOfPosition(argument.getStart(source));
  locations.push({path:entry,line:pos.line+1,column:pos.character+1,endLine:pos.line+1});
 }
 return {reason:'DOM_TYPES_CHECKED',locations};
}
let bufferResult;
if(payload.bufferProbe){
 try{bufferResult=bufferProbe(payload.bufferProbe);}
 catch{bufferResult={reason:'TYPE_CHECK_INCOMPLETE'};}
}
const cpu=process.cpuUsage();
const result={bufferResult,parserVersion:ts.version,nodeVersion:process.versions.node,observationLimits,parserReportedCpuSeconds:(cpu.user+cpu.system)/1000000,observations,parseErrors,dynamicLoads,aliasLoads,dynamicConfigs,omittedObservations,omittedSymbols,unresolvedAliases,
 sourceEvaluationPerformed:false,projectImportsResolved:false};
let output=JSON.stringify(result);
if(payload.directed){
 // Preserve a valid partial result when the process transport would cut off the JSON.
 while(Buffer.byteLength(output)>65536&&observations.length){
  const rank=Math.min(...observations.map(row=>prioritized.get(row)));
  observations.splice(observations.findLastIndex(row=>prioritized.get(row)===rank),1);
  result.omittedObservations++;
  output=JSON.stringify(result);
 }
}
process.stdout.write(output);
