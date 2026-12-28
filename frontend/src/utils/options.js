// 机票委托表单可选项（用户端与子组件共用；纯数据无副作用）

export const CITY_OPTIONS = [
  '福州', '成都', '北京', '上海', '广州', '深圳', '杭州', '重庆', '西安', '厦门',
  '昆明', '南京', '武汉', '长沙', '青岛', '三亚', '海口', '天津', '郑州', '济南',
  '大连', '沈阳', '哈尔滨', '长春', '贵阳', '南宁', '兰州', '太原', '乌鲁木齐',
  '呼和浩特', '银川', '西宁', '南昌', '合肥', '石家庄', '宁波', '温州', '珠海',
  '无锡', '桂林', '丽江', '泉州', '揭阳', '绵阳', '泸州', '宜宾', '南充', '万州',
  '香港', '澳门', '台北', '东京', '大阪', '首尔', '新加坡', '曼谷', '吉隆坡',
  '伦敦', '巴黎', '法兰克福', '纽约', '洛杉矶', '悉尼', '墨尔本', '迪拜',
]

export const AIRLINE_OPTIONS = [
  '国航', '东航', '南航', '海航', '川航', '厦航', '深航', '山航', '吉祥', '春秋',
  '奥凯', '天津航空', '首都航空', '西部航空', '成都航空', '长龙航空',
]

export const TIME_OPTIONS = [
  { value: '', label: '不限时段' },
  { value: '早', label: '早班（05–12 点）' },
  { value: '午', label: '午间（12–16 点）' },
  { value: '晚', label: '晚班（16–24 点）' },
  { value: '红眼', label: '凌晨/红眼（00–05 点）' },
]

export const FARE_TIER_OPTIONS = [
  { value: '', label: '不限票价档位' },
  { value: 'economy_full', label: '经济舱全价档' },
  { value: 'economy_standard', label: '经济舱标准/折扣档' },
  { value: 'economy_discount', label: '经济舱特价档' },
  { value: 'business_flex', label: '商务舱（灵活）' },
  { value: 'first_flex', label: '头等舱（灵活）' },
  { value: 'basic', label: '特价基础档（不可退改）' },
]

export const CABIN_OPTIONS = [
  { value: '', label: '不限舱等' },
  { value: 'economy', label: '经济舱' },
  { value: 'business', label: '商务舱' },
  { value: 'first', label: '头等舱' },
]

export const QUICK_BUDGETS = [600, 800, 1000, 1500]

export const SOURCE_LABEL = {
  cloud_llm: '云端大模型',
  cloud_vision: '云端多模态',
  local_model: '本地端侧模型',
  offline_local: '端侧离线草稿',
  rules: '规则兜底',
  none: '未识别',
}
