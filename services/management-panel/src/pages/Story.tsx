export default function Story() {
  const chapters = [
    ['STEP 01', 'Servers rise.', 'Deploy your own server without SSH.', 'linear-gradient(135deg,#120023,#7C0639,#D8473F,#F6AF56)'],
    ['STEP 02', 'Apps deploy.', 'Pick a repo. Click deploy. Watch logs stream.', 'linear-gradient(135deg,#080014,#1A5CAC,#3EA3E1,#D8F5F3)'],
    ['STEP 03', 'Health turns green.', 'Monitoring, metrics and alerts in one panel.', 'linear-gradient(135deg,#010806,#006236,#18AB56,#58EE79)'],
    ['INFRA PILOT', 'Your fleet. Your rules.', 'Open source. Self-hosted. One Linux server.', 'linear-gradient(135deg,#0A088F,#133495,#4577D2,#D7ECF4)'],
  ];
  return <main>{chapters.map(([k,h,p,bg]) => <section key={h} style={{minHeight:'100vh',background:bg,color:'#fff',display:'flex',flexDirection:'column',justifyContent:'center',padding:'8vw'}}><div style={{letterSpacing:'.2em',opacity:.7}}>{k}</div><h1 style={{fontSize:'clamp(48px,10vw,140px)',lineHeight:.95,margin:0}}>{h}</h1><p style={{fontSize:'clamp(20px,3vw,36px)',maxWidth:700}}>{p}</p></section>)}</main>;
}
