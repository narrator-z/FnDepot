export const I18N = {
  'zh-CN': {
    brandSub:'飞牛反向代理', refresh:'刷新', fnosSettings:'飞牛应用设置',
    navOverview:'总览', navEntry:'入口与飞牛系统', navCerts:'证书与 TLS', navRoutes:'路由与服务',
    navSecurity:'安全与插件', navLogs:'日志与诊断', navSettings:'设置',
    admin:'管理员', readonly:'只读', save:'保存并重生成', add:'添加', del:'删除',
    apply:'应用', preview:'预览', copy:'复制', edit:'编辑', cancel:'取消',
    readOnlyTip:'当前为只读服务目录，仅展示已发布入口。'
  },
  'en-US': {
    brandSub:'fnOS Reverse Proxy', refresh:'Refresh', fnosSettings:'fnOS App Settings',
    navOverview:'Overview', navEntry:'Entry & fnOS', navCerts:'Certificates & TLS', navRoutes:'Routes & Services',
    navSecurity:'Security & Plugins', navLogs:'Logs & Diagnostics', navSettings:'Settings',
    admin:'Admin', readonly:'Read-only', save:'Save & Regenerate', add:'Add', del:'Delete',
    apply:'Apply', preview:'Preview', copy:'Copy', edit:'Edit', cancel:'Cancel',
    readOnlyTip:'Read-only service directory. Only published entries are shown.'
  }
};
export function t(key, lang){ return (I18N[lang] || I18N['zh-CN'])[key] || (I18N['zh-CN'][key] || key); }
