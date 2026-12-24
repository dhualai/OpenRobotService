import time
import requests
import json
import asyncio
import hashlib
import random
import os
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from urllib.parse import quote
from app.core.config import settings

logger = logging.getLogger(__name__)


class WechatService:

    def __init__(self):
        self.session = requests.Session()
        self.access_token_info = {
            'access_token': '',
            'expires_at': 0
        }
        self.jsapi_ticket_info = {
            'jsapi_ticket': '',
            'expires_at': 0
        }

    def _invalidate_token_cache(self) -> None:
        """清除 access_token 缓存，强制下次 get_access_token() 向微信拉新 token。

        触发时机：微信返回 40001 / 42001 时，表示当前 token 已失效
        （被多进程互踢或自然过期），必须清掉让下次走 CGI 重新拉。
        """
        self.access_token_info['access_token'] = ''
        self.access_token_info['expires_at'] = 0

    def get_access_token(self) -> Optional[str]:
        now = int(time.time())

        if self.access_token_info['access_token'] and self.access_token_info['expires_at'] > now:
            return self.access_token_info['access_token']

        url = f'{settings.WECHAT_TOKEN_URL}?grant_type=client_credential&appid={settings.WECHAT_CONFIG["app_id"]}&secret={settings.WECHAT_CONFIG["app_secret"]}'

        try:
            response = self.session.get(url, timeout=5)
            result = response.json()

            if 'access_token' in result:
                self.access_token_info['access_token'] = result['access_token']
                self.access_token_info['expires_at'] = now + 7000
                return result['access_token']
            else:
                logger.error(f'获取access_token失败: {result}')
                return None
        except Exception as e:
            logger.error(f'请求access_token异常: {e}')
            return None

    def send_message_to_user(self, open_id: str, content: str, url: Optional[str] = None) -> bool:
        access_token = self.get_access_token()
        if not access_token:
            return False

        url_endpoint = f'{settings.WECHAT_SEND_MESSAGE_URL}?access_token={access_token}'

        data = {
            'touser': open_id,
            'msgtype': 'text',
            'text': {
                'content': content + (f'\n\n点击查看：{url}' if url else '')
            }
        }
        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url_endpoint, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode') == 0:
                logger.info(f'成功推送消息给用户 {open_id}')
                return True

            # access_token 失效 → 清缓存重试一次
            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效(errcode={result.get("errcode")})，刷新后重试')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_SEND_MESSAGE_URL}?access_token={new_token}'
                    response2 = self.session.post(retry_url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
                    result2 = response2.json()
                    if result2.get('errcode') == 0:
                        logger.info(f'文本消息重试成功，用户 {open_id}')
                        return True
                    logger.warning(f'文本消息重试仍失败: {result2}')
                return False

            logger.warning(f'推送消息失败: {result}')
            return False
        except Exception as e:
            logger.error(f'请求推送消息异常: {e}')
            return False

    def send_link_message_to_user(self, open_id: str, title: str, description: str, url: str) -> bool:
        access_token = self.get_access_token()
        if not access_token:
            return False, {"errmsg": "获取access_token失败"}

        url_endpoint = f'{settings.WECHAT_SEND_MESSAGE_URL}?access_token={access_token}'

        data = {
            'touser': open_id,
            'msgtype': 'link',
            'link': {
                'title': title,
                'description': description,
                'url': url
            }
        }
        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url_endpoint, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode') == 0:
                logger.info(f'成功推送链接消息给用户 {open_id}')
                return True, None

            # access_token 失效 → 清缓存重试一次
            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效(errcode={result.get("errcode")})，刷新后重试')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_SEND_MESSAGE_URL}?access_token={new_token}'
                    response2 = self.session.post(retry_url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
                    result2 = response2.json()
                    if result2.get('errcode') == 0:
                        logger.info(f'链接消息重试成功，用户 {open_id}')
                        return True, None
                    logger.warning(f'链接消息重试仍失败: {result2}')
                    return False, result2
                logger.warning('刷新 access_token 失败，无法重试链接消息')
                return False, result

            logger.warning(f'推送链接消息失败: {result}')
            return False, result
        except Exception as e:
            logger.error(f'请求推送链接消息异常: {e}')
            return False, {'errcode': -1, 'errmsg': str(e)}

    def send_news_message_to_user(self, open_id: str, title: str, description: str, url: str, picurl: str = '') -> bool:
        """通过客服消息接口推送图文卡片（news 类型），带标题、描述、缩略图和跳转链接。"""
        access_token = self.get_access_token()
        if not access_token:
            return False

        url_endpoint = f'{settings.WECHAT_SEND_MESSAGE_URL}?access_token={access_token}'

        articles = [{
            'title': title,
            'description': description,
            'url': url,
        }]
        if picurl:
            articles[0]['picurl'] = picurl

        data = {
            'touser': open_id,
            'msgtype': 'news',
            'news': {
                'articles': articles,
            }
        }
        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url_endpoint, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode') == 0:
                logger.info(f'成功推送图文消息给用户 {open_id}')
                return True

            # access_token 失效 → 清缓存重试一次
            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效(errcode={result.get("errcode")})，刷新后重试')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_SEND_MESSAGE_URL}?access_token={new_token}'
                    response2 = self.session.post(retry_url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
                    result2 = response2.json()
                    if result2.get('errcode') == 0:
                        logger.info(f'图文消息重试成功，用户 {open_id}')
                        return True
                    logger.warning(f'图文消息重试仍失败: {result2}')
                return False

            logger.warning(f'推送图文消息失败: {result}')
            return False
        except Exception as e:
            logger.error(f'请求推送图文消息异常: {e}')
            return False

    def send_template_message(self, open_id: str, data: Dict, link_url: Optional[str] = None, template_id: str = None) -> bool:
        if template_id is None:
            template_id = 'TukPKMkubGh-SRmWQjHxV027zUYwcCbDUSxcJh-fCMA'

        access_token = self.get_access_token()
        if not access_token:
            return False, {"errmsg": "获取access_token失败"}

        def _build_request_data() -> dict:
            if link_url:
                return {
                    'touser': open_id,
                    'template_id': template_id,
                    'data': data,
                    'url': link_url,
                }
            return {
                'touser': open_id,
                'template_id': template_id,
                'data': data,
            }

        url = f'{settings.WECHAT_TEMPLATE_MESSAGE_URL}?access_token={access_token}'

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url, data=json.dumps(_build_request_data(), ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode') == 0:
                logger.info(f'成功推送模板消息给用户 {open_id}')
                return True, None

            # access_token 失效（40001 被其他进程互踢 / 42001 自然过期）→ 清缓存重试一次
            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效(errcode={result.get("errcode")})，刷新后重试: {result}')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_TEMPLATE_MESSAGE_URL}?access_token={new_token}'
                    response2 = self.session.post(retry_url, data=json.dumps(_build_request_data(), ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
                    result2 = response2.json()
                    if result2.get('errcode') == 0:
                        logger.info(f'模板消息重试成功，用户 {open_id}')
                        return True, None
                    else:
                        logger.warning(f'模板消息重试仍失败: {result2}')
                        return False, result2
                logger.warning('刷新 access_token 失败，无法重试模板消息')
                return False, result

            logger.warning(f'推送模板消息失败: {result}')
            return False, result
        except Exception as e:
            logger.error(f'请求推送模板消息异常: {e}')
            return False, {'errcode': -1, 'errmsg': str(e)}

    def get_user_list(self, next_openid: str = '') -> Optional[Dict]:
        access_token = self.get_access_token()
        if not access_token:
            return None

        url = f'{settings.WECHAT_USER_LIST_URL}?access_token={access_token}&next_openid={next_openid}'

        try:
            response = self.session.get(url, timeout=5)
            result = response.json()

            if 'data' in result and 'openid' in result['data']:
                return result
            else:
                print(f'获取用户列表失败: {result}')
                return None
        except Exception as e:
            print(f'请求用户列表异常: {e}')
            return None

    async def get_user_info(self, openid: str, lang: str = 'zh_CN') -> Optional[Dict]:
        """获取用户基本信息（订阅状态）。

        调用微信公众号接口 GET /cgi-bin/user/info 获取用户信息，
        返回 subscribe 字段标识是否关注（1=已关注，0=未关注）。
        """
        access_token = self.get_access_token()
        if not access_token:
            logger.error('获取access_token失败，无法获取用户信息')
            return None

        url = f'{settings.WECHAT_USER_INFO_URL}?access_token={access_token}&openid={openid}&lang={lang}'

        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.session.get(url, timeout=5)
            )
            result = response.json()

            if 'subscribe' in result:
                return result
            else:
                logger.warning(f'获取用户信息失败: {result}')
                return result
        except Exception as e:
            logger.error(f'请求用户信息异常: {e}')
            return None

    async def batch_get_user_info(self, user_list: List[Dict]) -> Optional[Dict]:
        """批量获取用户基本信息。

        调用微信公众号接口 POST /cgi-bin/user/info/batchget，一次最多拉取 100 个用户。
        user_list 形如 [{"openid": "...", "lang": "zh_CN"}, ...]，lang 可省略（默认 zh_CN）。
        返回 {"user_info_list": [...]}；调用失败返回 None，微信错误响应原样返回。
        """
        if not user_list:
            logger.warning('user_list 为空，跳过批量获取用户信息')
            return None

        # 微信接口单次最多 100 条，超出直接拒绝；按需分批串行
        batch_size = 100
        aggregated: List[Dict] = []

        for start in range(0, len(user_list), batch_size):
            chunk = user_list[start:start + batch_size]
            access_token = self.get_access_token()
            if not access_token:
                logger.error('获取access_token失败，无法批量获取用户信息')
                return None

            url = f'{settings.WECHAT_USER_BATCH_INFO_URL}?access_token={access_token}'
            data = {'user_list': chunk}

            try:
                loop = asyncio.get_event_loop()
                response = await loop.run_in_executor(
                    None,
                    lambda d=data: self.session.post(
                        url,
                        data=json.dumps(d, ensure_ascii=False).encode('utf-8'),
                        headers={'Content-Type': 'application/json'},
                        timeout=10,
                    ).json()
                )
                if 'user_info_list' in response:
                    aggregated.extend(response['user_info_list'])
                else:
                    logger.warning(f'批量获取用户信息失败: {response}')
                    return response
            except Exception as e:
                logger.error(f'请求批量用户信息异常: {e}')
                return None

        return {'user_info_list': aggregated}

    async def get_user_summary(self, begin_date: str, end_date: str) -> Optional[Dict]:
        """获取用户增减数据。

        调用微信 /cgi-bin/datacube/getusersummary 接口。微信限制单次查询最大跨度7天，
        本方法自动按7天分批串行调用并合并 list。
        返回 {"list": [...]}，每项含 ref_date/user_source/new_user/cancel_user；
        日期格式错误返回 {"errcode": -1, "errmsg": "..."}，调用失败返回 None，微信
        错误响应原样返回（由调用方判断 errcode）。
        """
        try:
            begin = datetime.strptime(begin_date, '%Y-%m-%d')
            end = datetime.strptime(end_date, '%Y-%m-%d')
        except ValueError:
            return {'errcode': -1, 'errmsg': '日期格式错误，需为 yyyy-MM-dd'}

        if begin > end:
            return {'errcode': -1, 'errmsg': 'begin_date 不能晚于 end_date'}

        # 微信数据统计接口有 T+1 延迟，end_date 不能为今天或未来日期（最早可查到昨日）
        today = datetime.now().date()
        if end.date() >= today:
            return {
                'errcode': -1,
                'errmsg': f'end_date 不能为今天或未来日期（微信数据统计有T+1延迟，最早可查到昨日；今天为 {today.strftime("%Y-%m-%d")}）'
            }

        chunk_span = timedelta(days=7)  # 微信限制单次最大跨度7天
        one_day = timedelta(days=1)
        aggregated: List[Dict] = []

        cur_begin = begin
        while cur_begin <= end:
            cur_end = min(cur_begin + chunk_span, end)
            access_token = self.get_access_token()
            if not access_token:
                logger.error('获取access_token失败，无法获取用户增减数据')
                return None

            url = f'{settings.WECHAT_USER_SUMMARY_URL}?access_token={access_token}'
            data = {
                'begin_date': cur_begin.strftime('%Y-%m-%d'),
                'end_date': cur_end.strftime('%Y-%m-%d'),
            }

            try:
                loop = asyncio.get_event_loop()
                resp = await loop.run_in_executor(
                    None,
                    lambda d=data: self.session.post(
                        url,
                        data=json.dumps(d, ensure_ascii=False).encode('utf-8'),
                        headers={'Content-Type': 'application/json'},
                        timeout=10,
                    )
                )
                # 微信 datacube 接口在 end_date 为今天/未来或账号无数据权限时可能返回空体
                raw = resp.content
                if not raw:
                    logger.warning(f'获取用户增减数据失败: 微信返回空响应 (HTTP {resp.status_code})')
                    return {'errcode': -1, 'errmsg': f'微信返回空响应 (HTTP {resp.status_code})'}
                try:
                    response = json.loads(raw)
                except json.JSONDecodeError:
                    snippet = resp.text[:200] if resp.text else ''
                    logger.warning(
                        f'获取用户增减数据失败: 微信返回非JSON响应 (HTTP {resp.status_code}): {snippet}'
                    )
                    return {'errcode': -1, 'errmsg': f'微信返回非JSON响应 (HTTP {resp.status_code}): {snippet}'}
                if 'list' in response:
                    aggregated.extend(response['list'])
                else:
                    logger.warning(f'获取用户增减数据失败: {response}')
                    return response
            except Exception as e:
                logger.error(f'请求用户增减数据异常: {e}')
                return None

            cur_begin = cur_end + one_day

        return {'list': aggregated}

    def broadcast_message(self, content: str) -> bool:
        user_list_result = self.get_user_list()
        if not user_list_result or 'data' not in user_list_result or 'openid' not in user_list_result['data']:
            print('获取用户列表失败，无法进行广播')
            return False

        open_ids = user_list_result['data']['openid']
        success_count = 0
        fail_count = 0

        for open_id in open_ids:
            if self.send_message_to_user(open_id, content):
                success_count += 1
            else:
                fail_count += 1

            time.sleep(0.1)

        print(f'广播完成，成功: {success_count}, 失败: {fail_count}')
        return success_count > 0

    def create_wechat_menu(self) -> bool:
        access_token = self.get_access_token()
        if not access_token:
            print("获取access_token失败，无法创建菜单")
            return False

        try:
            config_dir = os.path.join(os.path.dirname(__file__), "..", "config")
            menu_path = os.path.join(config_dir, "menu.json")
            with open(menu_path, "r", encoding="utf-8") as f:
                menu_data = json.load(f)

            regular_menu_data = {"button": menu_data.get("button", [])}

            url = f"{settings.WECHAT_MENU_CREATE_URL}?access_token={access_token}"

            headers = {'Content-Type': 'application/json'}
            menu_json = json.dumps(regular_menu_data, ensure_ascii=False)
            response = self.session.post(url, data=menu_json.encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode') == 0:
                print("微信服务号菜单创建成功")
                return True
            else:
                print(f"微信服务号菜单创建失败: {result}")
                return False
        except FileNotFoundError:
            print("menu.json文件不存在")
            return False
        except json.JSONDecodeError as e:
            print(f"解析menu.json文件失败: {e}")
            return False
        except Exception as e:
            print(f"创建微信服务号菜单时发生异常: {e}")
            return False

    def get_wechat_menu(self) -> Optional[Dict]:
        access_token = self.get_access_token()
        if not access_token:
            print("获取access_token失败，无法获取菜单")
            return None

        try:
            url = f"{settings.WECHAT_MENU_GET_URL}?access_token={access_token}"
            response = self.session.get(url, timeout=5)
            result = response.json()

            if 'menu' in result or 'conditionalmenu' in result:
                print("成功获取微信服务号菜单")
                return result
            else:
                print(f"获取微信服务号菜单失败: {result}")
                return None
        except Exception as e:
            print(f"获取微信服务号菜单时发生异常: {e}")
            return None

    def delete_wechat_menu(self) -> bool:
        access_token = self.get_access_token()
        if not access_token:
            print("获取access_token失败，无法删除菜单")
            return False

        try:
            url = f"{settings.WECHAT_MENU_DELETE_URL}?access_token={access_token}"
            response = self.session.get(url, timeout=5)
            result = response.json()

            if result.get('errcode') == 0:
                print("微信服务号菜单删除成功")
                return True
            else:
                print(f"微信服务号菜单删除失败: {result}")
                return False
        except Exception as e:
            print(f"删除微信服务号菜单时发生异常: {e}")
            return False

    def create_conditional_menu(self, menu_data: Dict) -> Optional[str]:
        access_token = self.get_access_token()
        if not access_token:
            print("获取access_token失败，无法创建个性化菜单")
            return None

        try:
            url = f"{settings.WECHAT_MENU_ADDCONDITIONAL_URL}?access_token={access_token}"
            headers = {'Content-Type': 'application/json'}
            menu_json = json.dumps(menu_data, ensure_ascii=False)
            response = self.session.post(url, data=menu_json.encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode', 0) == 0:
                print("个性化菜单创建成功")
                return result.get('menuid')
            else:
                print(f"个性化菜单创建失败: {result}")
                return None
        except Exception as e:
            print(f"创建个性化菜单时发生异常: {e}")
            return None

    def create_conditional_menu_from_file(self) -> List[str]:
        access_token = self.get_access_token()
        if not access_token:
            print("获取access_token失败，无法创建个性化菜单")
            return []

        try:
            config_dir = os.path.join(os.path.dirname(__file__), "..", "config")
            menu_path = os.path.join(config_dir, "conditional_menu.json")
            with open(menu_path, "r", encoding="utf-8") as f:
                menu_data = json.load(f)

            menu_ids = []

            if not self.create_wechat_menu():
                print("创建默认菜单失败，无法继续创建个性化菜单")
                return []

            if "conditionalmenu" in menu_data:
                for conditional_menu in menu_data["conditionalmenu"]:
                    if "matchrule" not in conditional_menu:
                        print("conditionalmenu缺少matchrule字段，跳过该个性化菜单")
                        continue

                    menuid = self.create_conditional_menu(conditional_menu)
                    if menuid:
                        menu_ids.append(menuid)
            elif "matchrule" in menu_data:
                menuid = self.create_conditional_menu(menu_data)
                if menuid:
                    menu_ids.append(menuid)
            else:
                print("conditional_menu.json文件缺少matchrule字段，无法创建个性化菜单")

            return menu_ids
        except FileNotFoundError:
            print("conditional_menu.json文件不存在")
            return []
        except json.JSONDecodeError as e:
            print(f"解析conditional_menu.json文件失败: {e}")
            return []
        except Exception as e:
            print(f"从文件创建个性化菜单时发生异常: {e}")
            return []

    def delete_conditional_menu(self, menuid: str) -> bool:
        access_token = self.get_access_token()
        if not access_token:
            print("获取access_token失败，无法删除个性化菜单")
            return False

        try:
            url = f"{settings.WECHAT_MENU_DELCONDITIONAL_URL}?access_token={access_token}"
            headers = {'Content-Type': 'application/json'}
            data = json.dumps({'menuid': menuid}, ensure_ascii=False)
            response = self.session.post(url, data=data.encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode') == 0:
                print("个性化菜单删除成功")
                return True
            else:
                print(f"个性化菜单删除失败: {result}")
                return False
        except Exception as e:
            print(f"删除个性化菜单时发生异常: {e}")
            return False

    def try_match_menu(self, user_id: str) -> Optional[Dict]:
        access_token = self.get_access_token()
        if not access_token:
            print("获取access_token失败，无法测试个性化菜单")
            return None

        try:
            url = f"{settings.WECHAT_MENU_TRYCATCH_URL}?access_token={access_token}"
            headers = {'Content-Type': 'application/json'}
            data = json.dumps({'user_id': user_id}, ensure_ascii=False)
            response = self.session.post(url, data=data.encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if 'menu' in result:
                print("成功获取匹配的个性化菜单")
                return result
            else:
                print(f"测试个性化菜单失败: {result}")
                return None
        except Exception as e:
            print(f"测试个性化菜单时发生异常: {e}")
            return None

    async def get_openid(self, code: str, app_id: str, app_secret: str) -> Optional[Dict]:
        url = f"https://api.weixin.qq.com/sns/oauth2/access_token?appid={app_id}&secret={app_secret}&code={code}&grant_type=authorization_code"

        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.session.get(url, timeout=5)
            )
            result = response.json()

            if 'openid' in result:
                return result
            else:
                print(f'获取openid失败: {result}')
                return result
        except Exception as e:
            print(f'请求openid异常: {e}')
            return None

    async def get_sns_userinfo(self, access_token: str, openid: str, lang: str = 'zh_CN') -> Optional[Dict]:
        """网页授权获取用户基本信息（sns/userinfo）。

        注意：这里的 access_token 是「网页授权接口调用凭证」，即 sns/oauth2/access_token
        返回的 access_token，**不是** get_access_token() 取到的基础支持 access_token。
        且 OAuth scope 必须为 snsapi_userinfo 才能拿到 nickname/headimgurl。
        """
        url = f"https://api.weixin.qq.com/sns/userinfo?access_token={access_token}&openid={openid}&lang={lang}"

        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.session.get(url, timeout=5)
            )
            # 微信该接口返回 Content-Type 多为 text/plain 且常不带 charset，
            # requests 会默认按 ISO-8859-1 解码 → 汉字昵称变乱码（如「四叉大哥」→「åå²å¤§å¥」）。
            # 直接从原始字节解析 JSON，强制 UTF-8，避开编码猜测。
            result = json.loads(response.content)

            if 'openid' in result:
                return result
            else:
                print(f'获取微信用户信息失败: {result}')
                return result
        except Exception as e:
            print(f'请求微信用户信息异常: {e}')
            return None

    async def download_avatar(self, url: str) -> Optional[tuple]:
        """下载微信头像图片字节。

        成功返回 (image_bytes, content_type)，content_type 取响应头、兜底 image/jpeg；
        失败返回 None。
        """
        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.session.get(url, timeout=10)
            )
            if response.status_code == 200:
                content_type = response.headers.get('Content-Type') or 'image/jpeg'
                return response.content, content_type
            print(f'下载微信头像失败: HTTP {response.status_code}')
            return None
        except Exception as e:
            print(f'下载微信头像异常: {e}')
            return None

    def get_jsapi_ticket(self) -> Optional[str]:
        now = int(time.time())

        if self.jsapi_ticket_info['jsapi_ticket'] and self.jsapi_ticket_info['expires_at'] > now:
            return self.jsapi_ticket_info['jsapi_ticket']

        access_token = self.get_access_token()
        if not access_token:
            print("获取access_token失败，无法获取jsapi_ticket")
            return None

        url = f"https://api.weixin.qq.com/cgi-bin/ticket/getticket?access_token={access_token}&type=jsapi"

        try:
            response = self.session.get(url, timeout=5)
            result = response.json()

            if result.get('errcode') == 0 and 'ticket' in result:
                self.jsapi_ticket_info['jsapi_ticket'] = result['ticket']
                self.jsapi_ticket_info['expires_at'] = now + 7000
                return result['ticket']
            else:
                print(f'获取jsapi_ticket失败: {result}')
                return None
        except Exception as e:
            print(f'请求jsapi_ticket异常: {e}')
            return None

    def generate_nonce_str(self, length: int = 16) -> str:
        chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
        return ''.join(random.choice(chars) for _ in range(length))

    def generate_signature(self, jsapi_ticket: str, nonce_str: str, timestamp: int, url: str) -> str:
        params = [
            f'jsapi_ticket={jsapi_ticket}',
            f'noncestr={nonce_str}',
            f'timestamp={timestamp}',
            f'url={url}'
        ]
        params.sort()

        string1 = '&'.join(params)

        sha = hashlib.sha1(string1.encode('utf-8'))
        return sha.hexdigest()

    async def get_js_sdk_config(self, url: str) -> Optional[Dict]:
        try:
            jsapi_ticket = self.get_jsapi_ticket()
            if not jsapi_ticket:
                print("获取jsapi_ticket失败，无法生成JS-SDK配置")
                return None

            nonce_str = self.generate_nonce_str()
            timestamp = int(time.time())

            signature = self.generate_signature(jsapi_ticket, nonce_str, timestamp, url)

            return {
                'appId': settings.WECHAT_CONFIG['app_id'],
                'timestamp': timestamp,
                'nonceStr': nonce_str,
                'signature': signature
            }
        except Exception as e:
            print(f'获取JS-SDK配置异常: {e}')
            return None

    def get_tags(self) -> Optional[Dict]:
        access_token = self.get_access_token()
        if not access_token:
            return None

        url = f'{settings.WECHAT_TAGS_GET_URL}?access_token={access_token}'

        try:
            response = self.session.get(url, timeout=5)
            result = response.json()

            if result.get('errcode', 0) == 0:
                return result
            else:
                print(f'获取标签失败: {result}')
                return None
        except Exception as e:
            print(f'请求获取标签异常: {e}')
            return None

    def create_tag(self, name: str) -> Optional[Dict]:
        access_token = self.get_access_token()
        if not access_token:
            return None

        url = f'{settings.WECHAT_TAGS_CREATE_URL}?access_token={access_token}'

        data = {
            'tag': {
                'name': name
            }
        }

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode', 0) == 0:
                return result
            else:
                print(f'创建标签失败: {result}')
                return None
        except Exception as e:
            print(f'请求创建标签异常: {e}')
            return None

    def update_tag(self, tag_id: int, name: str) -> bool:
        access_token = self.get_access_token()
        if not access_token:
            return False

        url = f'{settings.WECHAT_TAGS_UPDATE_URL}?access_token={access_token}'

        data = {
            'tag': {
                'id': tag_id,
                'name': name
            }
        }

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode', 0) == 0:
                return True
            else:
                print(f'更新标签失败: {result}')
                return False
        except Exception as e:
            print(f'请求更新标签异常: {e}')
            return False

    def delete_tag(self, tag_id: int) -> bool:
        access_token = self.get_access_token()
        if not access_token:
            return False

        url = f'{settings.WECHAT_TAGS_DELETE_URL}?access_token={access_token}'

        data = {
            'tag': {
                'id': tag_id
            }
        }

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode', 0) == 0:
                return True
            else:
                print(f'删除标签失败: {result}')
                return False
        except Exception as e:
            print(f'请求删除标签异常: {e}')
            return False

    def batch_tagging(self, openid_list: List[str], tag_id: int) -> bool:
        access_token = self.get_access_token()
        if not access_token:
            return False

        url = f'{settings.WECHAT_TAGS_MEMBERS_BATCHTAGGING_URL}?access_token={access_token}'

        data = {
            'openid_list': openid_list,
            'tagid': tag_id
        }

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode', 0) == 0:
                return True
            else:
                print(f'批量打标签失败: {result}')
                return False
        except Exception as e:
            print(f'请求批量打标签异常: {e}')
            return False

    def batch_untagging(self, openid_list: List[str], tag_id: int) -> bool:
        access_token = self.get_access_token()
        if not access_token:
            return False

        url = f'{settings.WECHAT_TAGS_MEMBERS_BATCHUNTAGGING_URL}?access_token={access_token}'

        data = {
            'openid_list': openid_list,
            'tagid': tag_id
        }

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode', 0) == 0:
                return True
            else:
                print(f'批量取消标签失败: {result}')
                return False
        except Exception as e:
            print(f'请求批量取消标签异常: {e}')
            return False

    def get_tag_fans(self, tag_id: int, next_openid: str = '') -> Optional[Dict]:
        access_token = self.get_access_token()
        if not access_token:
            return None

        url = f'{settings.WECHAT_TAGS_MEMBERS_GET_URL}?access_token={access_token}'

        data = {
            'tagid': tag_id,
            'next_openid': next_openid
        }

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode', 0) == 0:
                return result
            else:
                print(f'获取标签下粉丝列表失败: {result}')
                return None
        except Exception as e:
            print(f'请求获取标签下粉丝列表异常: {e}')
            return None

    def get_tag_id_list(self, openid: str) -> Optional[Dict]:
        access_token = self.get_access_token()
        if not access_token:
            return None

        url = f'{settings.WECHAT_TAGS_GET_ID_LIST_URL}?access_token={access_token}'

        data = {
            'openid': openid
        }

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(url, data=json.dumps(data, ensure_ascii=False).encode('utf-8'), headers=headers, timeout=5)
            result = response.json()

            if result.get('errcode', 0) == 0:
                return result
            else:
                print(f'获取用户标签列表失败: {result}')
                return None
        except Exception as e:
            print(f'请求获取标签列表异常: {e}')
            return None

    def create_qrcode_ticket(
        self,
        scene_str: str,
        is_permanent: bool = False,
        expire_seconds: int = 2592000,
    ) -> Optional[Dict]:
        """创建带参数二维码的 ticket。

        Args:
            scene_str: 场景值字符串（1~64 字符），扫码后微信会通过 EventKey 回传
            is_permanent: 是否永久二维码（永久码数量最多 10 万）
            expire_seconds: 临时码有效期，最大 2592000 秒（30 天）

        Returns:
            微信返回的原始 dict: {ticket, expire_seconds, url}；失败返回 None
        """
        if not scene_str:
            logger.error('scene_str 不能为空')
            return None

        action_name = 'QR_LIMIT_STR_SCENE' if is_permanent else 'QR_STR_SCENE'

        body: Dict = {
            'action_name': action_name,
            'action_info': {
                'scene': {
                    'scene_str': scene_str,
                }
            }
        }

        if not is_permanent:
            body['expire_seconds'] = min(expire_seconds, 2592000)

        access_token = self.get_access_token()
        if not access_token:
            logger.error('获取 access_token 失败，无法创建二维码 ticket')
            return None

        url = f'{settings.WECHAT_QRCODE_CREATE_URL}?access_token={access_token}'

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(
                url,
                data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                headers=headers,
                timeout=5,
            )
            result = response.json()

            if 'ticket' in result:
                logger.info(f'二维码 ticket 创建成功: scene_str={scene_str}, ticket={result["ticket"][:20]}...')
                return result

            # access_token 失效 → 清缓存重试一次
            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效(errcode={result.get("errcode")})，刷新后重试创建二维码')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_QRCODE_CREATE_URL}?access_token={new_token}'
                    response2 = self.session.post(
                        retry_url,
                        data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                        headers=headers,
                        timeout=5,
                    )
                    result2 = response2.json()
                    if 'ticket' in result2:
                        logger.info(f'二维码 ticket 重试创建成功: scene_str={scene_str}')
                        return result2
                    logger.warning(f'二维码 ticket 重试仍失败: {result2}')
                return None

            logger.error(f'创建二维码 ticket 失败: {result}')
            return result
        except Exception as e:
            logger.error(f'请求创建二维码 ticket 异常: {e}')
            return None

    def get_qrcode_image_bytes(self, ticket: str) -> Optional[bytes]:
        """用 ticket 换取二维码图片二进制。

        该接口无需 access_token，ticket 需要 UrlEncode。
        成功返回图片字节（通常 image/jpeg），失败返回 None。
        """
        if not ticket:
            logger.error('ticket 不能为空')
            return None

        url = f'https://mp.weixin.qq.com/cgi-bin/showqrcode?ticket={quote(ticket)}'

        try:
            response = self.session.get(url, timeout=10)
            if response.status_code == 200:
                content_type = response.headers.get('Content-Type', '')
                if 'image' in content_type:
                    logger.info(f'二维码图片获取成功，大小 {len(response.content)} 字节')
                    return response.content
                else:
                    # 微信偶发返回 JSON 错误体而非图片
                    logger.warning(f'二维码返回非图片内容: Content-Type={content_type}, body={response.text[:200]}')
                    return None
            else:
                logger.error(f'二维码图片请求失败: HTTP {response.status_code}, body={response.text[:200]}')
                return None
        except Exception as e:
            logger.error(f'请求二维码图片异常: {e}')
            return None

    # ------------------------------------------------------------------
    # 发布能力：封面素材上传 → 正文图片上传 → 创建草稿 → 提交发布 → 查状态
    # ------------------------------------------------------------------

    def upload_permanent_image(self, image_bytes: bytes, filename: str = "cover.jpg") -> Optional[str]:
        """上传永久素材（封面图），返回 thumb_media_id。

        草稿新增时 thumb_media_id 必填，必须用永久素材 media_id。
        图片大小限制 ≤ 10MB，格式 jpg/png。
        成功返回 media_id 字符串，失败返回 None。
        """
        access_token = self.get_access_token()
        if not access_token:
            logger.error('获取 access_token 失败，无法上传永久素材')
            return None

        url = f'{settings.WECHAT_MATERIAL_ADD_URL}?access_token={access_token}&type=image'

        try:
            files = {'media': (filename, image_bytes, 'image/jpeg')}
            response = self.session.post(url, files=files, timeout=30)
            result = response.json()

            if 'media_id' in result:
                logger.info(f'永久素材上传成功: media_id={result["media_id"][:30]}...')
                return result['media_id']

            # access_token 失效 → 清缓存重试一次
            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效，刷新后重试上传永久素材')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_MATERIAL_ADD_URL}?access_token={new_token}&type=image'
                    files2 = {'media': (filename, image_bytes, 'image/jpeg')}
                    response2 = self.session.post(retry_url, files=files2, timeout=30)
                    result2 = response2.json()
                    if 'media_id' in result2:
                        logger.info(f'永久素材重试上传成功: media_id={result2["media_id"][:30]}...')
                        return result2['media_id']
                    logger.warning(f'永久素材重试仍失败: {result2}')
                return None

            logger.error(f'上传永久素材失败: {result}')
            return None
        except Exception as e:
            logger.error(f'请求上传永久素材异常: {e}')
            return None

    def upload_content_image(self, image_bytes: bytes, filename: str = "content.jpg") -> Optional[str]:
        """上传正文内嵌图片，返回微信域内 URL（img_url）。

        草稿 content 中的图片 URL 必须来自此接口，外部图片 URL 会被微信过滤。
        图片大小限制 ≤ 1MB。
        成功返回图片 URL 字符串，失败返回 None。
        """
        access_token = self.get_access_token()
        if not access_token:
            logger.error('获取 access_token 失败，无法上传正文图片')
            return None

        url = f'{settings.WECHAT_UPLOADIMG_URL}?access_token={access_token}'

        try:
            files = {'media': (filename, image_bytes, 'image/jpeg')}
            response = self.session.post(url, files=files, timeout=30)
            result = response.json()

            if 'url' in result:
                logger.info(f'正文图片上传成功: url={result["url"][:60]}...')
                return result['url']

            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效，刷新后重试上传正文图片')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_UPLOADIMG_URL}?access_token={new_token}'
                    files2 = {'media': (filename, image_bytes, 'image/jpeg')}
                    response2 = self.session.post(retry_url, files=files2, timeout=30)
                    result2 = response2.json()
                    if 'url' in result2:
                        logger.info(f'正文图片重试上传成功: url={result2["url"][:60]}...')
                        return result2['url']
                    logger.warning(f'正文图片重试仍失败: {result2}')
                return None

            logger.error(f'上传正文图片失败: {result}')
            return None
        except Exception as e:
            logger.error(f'请求上传正文图片异常: {e}')
            return None

    def create_draft(self, articles: List[Dict]) -> Optional[str]:
        """新增图文草稿到草稿箱，返回草稿 media_id。支持多图文（最多8篇）。

        Args:
            articles: 图文文章数组，每项结构：
                title (str): 标题（≤32字）
                content (str): 正文 HTML（<2万字符，图片URL必须来自 upload_content_image）
                thumb_media_id (str): 封面图永久素材ID（必填）
                author (str): 作者（≤16字，选填）
                digest (str): 摘要（≤120字，不填自动抓正文前54字）
                content_source_url (str): 原文链接（选填）
                need_open_comment (int): 是否打开评论（0/1）
                only_fans_can_comment (int): 是否仅粉丝可评论（0/1）

        Returns:
            草稿 media_id 字符串，失败返回 None
        """
        if not articles:
            logger.error('articles 不能为空')
            return None

        access_token = self.get_access_token()
        if not access_token:
            logger.error('获取 access_token 失败，无法创建草稿')
            return None

        url = f'{settings.WECHAT_DRAFT_ADD_URL}?access_token={access_token}'

        # 组装微信 articles 数组（自动过滤可选字段的空值）
        wechat_articles = []
        for art in articles:
            article = {
                'title': art['title'],
                'content': art['content'],
                'thumb_media_id': art['thumb_media_id'],
            }
            if art.get('author'):
                article['author'] = art['author']
            if art.get('digest'):
                article['digest'] = art['digest']
            if art.get('content_source_url'):
                article['content_source_url'] = art['content_source_url']
            article['need_open_comment'] = art.get('need_open_comment', 0)
            article['only_fans_can_comment'] = art.get('only_fans_can_comment', 0)
            wechat_articles.append(article)

        data = {'articles': wechat_articles}
        first_title = wechat_articles[0]['title'] if wechat_articles else ''

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(
                url,
                data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                headers=headers,
                timeout=30,
            )
            result = response.json()

            if 'media_id' in result:
                logger.info(f'草稿创建成功: {len(wechat_articles)}篇, 首篇标题={first_title}, media_id={result["media_id"][:30]}...')
                return result['media_id']

            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效，刷新后重试创建草稿')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_DRAFT_ADD_URL}?access_token={new_token}'
                    response2 = self.session.post(
                        retry_url,
                        data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                        headers=headers,
                        timeout=30,
                    )
                    result2 = response2.json()
                    if 'media_id' in result2:
                        logger.info(f'草稿重试创建成功: media_id={result2["media_id"][:30]}...')
                        return result2['media_id']
                    logger.warning(f'草稿重试仍失败: {result2}')
                return None

            logger.error(f'创建草稿失败: {result}')
            return None
        except Exception as e:
            logger.error(f'请求创建草稿异常: {e}')
            return None

    def submit_publish(self, draft_media_id: str) -> Optional[str]:
        """提交草稿发布，返回 publish_id（发布任务ID）。

        发布是异步操作，submit 成功仅代表受理，需用 query_publish_status 轮询结果。
        发布后草稿将从草稿箱自动移除。
        成功返回 publish_id 字符串，失败返回 None。
        """
        access_token = self.get_access_token()
        if not access_token:
            logger.error('获取 access_token 失败，无法提交发布')
            return None

        url = f'{settings.WECHAT_FREEPUBLISH_SUBMIT_URL}?access_token={access_token}'

        data = {'media_id': draft_media_id}

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(
                url,
                data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                headers=headers,
                timeout=30,
            )
            result = response.json()

            if 'publish_id' in result:
                logger.info(f'发布提交成功: draft_media_id={draft_media_id[:30]}..., publish_id={result["publish_id"]}')
                return result['publish_id']

            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效，刷新后重试提交发布')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_FREEPUBLISH_SUBMIT_URL}?access_token={new_token}'
                    response2 = self.session.post(
                        retry_url,
                        data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                        headers=headers,
                        timeout=30,
                    )
                    result2 = response2.json()
                    if 'publish_id' in result2:
                        logger.info(f'发布重试提交成功: publish_id={result2["publish_id"]}')
                        return result2['publish_id']
                    logger.warning(f'发布重试仍失败: {result2}')
                return None

            logger.error(f'提交发布失败: {result}')
            return None
        except Exception as e:
            logger.error(f'请求提交发布异常: {e}')
            return None

    def query_publish_status(self, publish_id: str) -> Optional[Dict]:
        """查询发布任务状态和详情。

        返回微信原始响应，关键状态字段：
        - publish_status: 0=成功, 1=发布中, 2=原创校验失败, 3=失败
        - article_detail: 发布成功后的图文详情（含 article_id、页面链接等）
        失败返回 None。
        """
        access_token = self.get_access_token()
        if not access_token:
            logger.error('获取 access_token 失败，无法查询发布状态')
            return None

        url = f'{settings.WECHAT_FREEPUBLISH_GET_URL}?access_token={access_token}'

        data = {'publish_id': publish_id}

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(
                url,
                data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                headers=headers,
                timeout=30,
            )
            result = response.json()

            if 'publish_status' in result:
                return result

            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效，刷新后重试查询发布状态')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_FREEPUBLISH_GET_URL}?access_token={new_token}'
                    response2 = self.session.post(
                        retry_url,
                        data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                        headers=headers,
                        timeout=30,
                    )
                    result2 = response2.json()
                    if 'publish_status' in result2:
                        return result2
                    logger.warning(f'发布状态查询重试仍失败: {result2}')
                return None

            logger.warning(f'查询发布状态失败: {result}')
            return result
        except Exception as e:
            logger.error(f'请求查询发布状态异常: {e}')
            return None

    def get_published_articles(self, offset: int = 0, count: int = 10, no_content: int = 0) -> Optional[Dict]:
        """获取已成功发布的消息列表（freepublish/batchget）。

        Args:
            offset: 偏移位置，0 表示从第一个开始
            count: 返回数量，1~20
            no_content: 1=不返回 content 字段（列表用），0=返回（详情用）

        Returns:
            微信原始响应，包含 total_count / item_count / item 数组；失败返回 None
        """
        access_token = self.get_access_token()
        if not access_token:
            logger.error('获取 access_token 失败，无法查询已发布文章')
            return None

        url = f'{settings.WECHAT_FREEPUBLISH_BATCHGET_URL}?access_token={access_token}'
        data = {
            'offset': offset,
            'count': count,
            'no_content': no_content,
        }

        try:
            headers = {'Content-Type': 'application/json'}
            response = self.session.post(
                url,
                data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                headers=headers,
                timeout=30,
            )
            result = response.json()

            if 'item' in result:
                logger.info(f'已发布文章列表查询成功: total={result.get("total_count")}, 返回={result.get("item_count")}')
                return result

            if result.get('errcode') in (40001, 42001):
                logger.warning(f'access_token 失效，刷新后重试查询已发布文章')
                self._invalidate_token_cache()
                new_token = self.get_access_token()
                if new_token:
                    retry_url = f'{settings.WECHAT_FREEPUBLISH_BATCHGET_URL}?access_token={new_token}'
                    response2 = self.session.post(
                        retry_url,
                        data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                        headers=headers,
                        timeout=30,
                    )
                    result2 = response2.json()
                    if 'item' in result2:
                        return result2
                    logger.warning(f'已发布文章列表重试仍失败: {result2}')
                return None

            logger.warning(f'查询已发布文章列表失败: {result}')
            return result
        except Exception as e:
            logger.error(f'请求查询已发布文章列表异常: {e}')
            return None

    def request_debug(self, url: str, method: str, params: Dict, body: Dict) -> Optional[Dict]:
        access_token = self.get_access_token()
        if not access_token:
            return {'errcode': 400, 'errmsg': 'access_token is empty'}

        url = f'{settings.WECHAT_API_BASE_URL}{url}?access_token={access_token}'

        headers = {'Content-Type': 'application/json'}
        if method == "GET":
            response = self.session.get(url, params=params, timeout=30.0)
        elif method == "POST":
            response = self.session.post(url, params=params, json=body, headers=headers, timeout=30.0)
        else:
            return {'errcode': 400, 'errmsg': f"不支持的方法: {method}"}

        result = response.json()

        return result


wechat_service = WechatService()
