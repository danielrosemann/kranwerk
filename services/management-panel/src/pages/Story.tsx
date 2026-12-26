export default function Story() {
  const chapters = [
    ['STEP 01', 'Servers rise.', 'Deploy your own server without SSH.', '#7f1d1d'],
    ['STEP 02', 'Apps deploy.', 'Pick a repo. Click deploy. Watch logs stream.', '#111827'],
    ['STEP 03', 'Health turns green.', 'Monitoring, metrics and alerts in one panel.', '#064e3b'],
    ['INFRA PILOT', 'Your fleet. Your rules.', 'Open source. Self-hosted. One Linux server.', '#1e3a8a'],
  ];
  return <main>{chapters.map(([k,h,p,bg]) => <section key={h} style={{minHeight:'100vh',background:bg,color:'#fff',display:'flex',flexDirection:'column',justifyContent:'center',padding:'8vw'}}><div style={{letterSpacing:'.2em',opacity:.7}}>{k}</div><h1 style={{fontSize:'clamp(48px,10vw,140px)',lineHeight:.95,margin:0}}>{h}</h1><p style={{fontSize:'clamp(20px,3vw,36px)',maxWidth:700}}>{p}</p></section>)}</main>;
}
