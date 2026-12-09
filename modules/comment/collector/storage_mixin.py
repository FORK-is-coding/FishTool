"""评论采集器 - 去重入库

提供：
- _save_comments_to_db: 按 rpid 去重插入，创建视频记录与增量断点
"""
# 从 typing 导入符号
from typing import List, Dict, Any, Set, Iterator, Tuple
# 从 datetime 导入符号
from datetime import datetime
# 从 core.database 导入符号
from core.database import get_session, Comment, Video
# 从 core.logger 导入符号
from core.logger import get_logger

logger = get_logger(__name__)


# 兼容旧 SQLite 的绑定参数上限，同时把查询结果的生命周期限制在单批次。
_COMMENT_LOOKUP_BATCH_SIZE = 500


def _comments_with_existing(
    session, comments: List[Dict[str, Any]],
) -> Iterator[Tuple[Dict[str, Any], Dict[str, Comment]]]:
    for start in range(0, len(comments), _COMMENT_LOOKUP_BATCH_SIZE):
        batch = comments[start:start + _COMMENT_LOOKUP_BATCH_SIZE]
        rpids = [item.get('rpid') for item in batch if item.get('rpid') is not None]
        existing = {}
        if rpids:
            existing = {
                row.rpid: row
                for row in session.query(Comment).filter(Comment.rpid.in_(rpids)).all()
            }
        for item in batch:
            yield item, existing


class CommentStorageMixin:
    async def _save_comments_to_db(self, bvid: str, comments: List[Dict[str, Any]]) -> Dict[str, Any]:
        """保存评论到数据库
        # 持久化数据，防止丢失
        
        按 rpid 去重插入，同时创建视频记录与增量断点。
        # 实例化对象并准备使用
        
        Args:
            bvid: 视频BV号
            comments: 评论列表
        """
        session = None
        try:
            # 获取数据库会话对象
            session = get_session()
            
            # 先查询或创建视频记录（评论需要关联到视频表）
            from core.database import Video, Task
            # 根据 bvid 查询视频是否已存在
            video = session.query(Video).filter_by(bvid=bvid).first()
            real_title = (getattr(self, '_video_titles', {}) or {}).get(bvid, '').strip()
            # 空值/异常保护：不满足条件时跳过
            if not video:
                # 优先使用已采到的真实标题；无标题时维持旧占位符契约。
                video = Video(bvid=bvid, title=real_title or f"视频_{bvid}")
                # 加入集合/数据库会话
                session.add(video)
                # 刷新数据库会话
                session.flush()  # 立即刷新获取自增的 video.id
            elif real_title and (not video.title or video.title == f"视频_{bvid}"):
                video.title = real_title
            
            saved_count = 0
            batch_rpids: Set[Any] = set()
            # 同一批数据的重复项尚未 flush，必须先在内存中过滤。
            latest_rpid = None
            # 遍历所有待保存的评论数据
            # 每条评论按 rpid 去重，已存在则跳过
            for comment_data, existing_by_rpid in _comments_with_existing(session, comments):
                rpid = comment_data.get('rpid')
                # 先过滤本批次重复，避免 ORM 在 commit 时触发唯一键冲突。
                if rpid is None or rpid in batch_rpids:
                    continue
                batch_rpids.add(rpid)
                # rpid 列为字符串；接口给的整数 ID 按字符串形式匹配已有记录。
                existing = existing_by_rpid.get(str(rpid))

                # 已存在评论只原位补齐缺失的等级/会员/上下文字段，不重复插入。
                if existing:
                    changed = False
                    if not existing.level_info and comment_data.get('level_info'):
                        existing.level_info = comment_data['level_info']
                        changed = True
                    if existing.vip is None and comment_data.get('vip') is not None:
                        existing.vip = comment_data['vip']
                        changed = True
                    # 上下文补齐：仅在本次采集"已知"且旧库"未知/缺失"时补齐，
                    # 已知上下文绝不被未知覆盖（重新采集不破坏既有数据）。
                    new_status = comment_data.get('context_status')
                    old_status = existing.context_status
                    if new_status and new_status != 'unknown' and (not old_status or old_status == 'unknown'):
                        existing.context_status = new_status
                        existing.root_rpid = comment_data.get('root_rpid')
                        existing.parent_rpid = comment_data.get('parent_rpid')
                        changed = True
                    if changed:
                        saved_count += 1
                    continue
                
                # 创建新的评论ORM对象
                comment = Comment(
                    rpid=comment_data['rpid'],  # 评论唯一ID
                    video_id=video.id,  # 关联视频表ID
                    uid=comment_data['uid'],  # 评论者UID
                    uname=comment_data['uname'],  # 评论者昵称
                    level_info=comment_data.get('level_info'),  # 评论接口等级原始字段
                    vip=comment_data.get('vip'),  # 评论接口会员原始字段
                    content=comment_data['content'],  # 评论正文
                    ctime=comment_data['ctime'],  # 评论时间
                    like=comment_data.get('like', 0),  # 点赞数
                    reply_count=comment_data.get('reply_count', 0),  # 回复数
                    sentiment='neutral',  # 默认情感标签为中性，等待后续情感分析
                    root_rpid=comment_data.get('root_rpid'),  # 根评论 rpid（顶层为 None）
                    parent_rpid=comment_data.get('parent_rpid'),  # 父评论 rpid（顶层为 None）
                    context_status=comment_data.get('context_status'),  # 上下文状态（缺省未知）
                )
                # 添加到会话等待提交
                # 将元素加入容器/布局
                session.add(comment)
                # 成功计数+1
                saved_count += 1
                
                # 更新最新rpid（用于下次增量采集的起点）
                # 按数值大小取最大，保证断点单调递增
                if latest_rpid is None or comment_data['rpid'] > latest_rpid:
                    # 赋值并准备后续使用
                    latest_rpid = comment_data['rpid']
            
            # 写入 checkpoint：保存最新 rpid 到 Task 表
            # 有新增评论才写 checkpoint
            # 记录最新 rpid 供下次增量采集使用
            if latest_rpid:
                # 赋值并准备后续使用
                task = Task(
                    task_type='comment_collect',
                    params={'bvid': bvid},
                    status='completed',
                    checkpoint={'last_rpid': latest_rpid},
                    result={'saved_count': saved_count},
                    completed_at=datetime.now(),
                    started_at=datetime.now()
                )
                # 加入集合/数据库会话
                session.add(task)
                logger.info(f"写入 checkpoint: last_rpid={latest_rpid}")
            
            # 提交事务
            session.commit()
            logger.info(f"保存了 {saved_count} 条新评论到数据库")
            self.last_save_result = {'success': True, 'saved_count': saved_count, 'warning': None}
            return self.last_save_result
            
        # 保存失败回滚事务，保证数据库一致性
        # 异常时已提交的评论不受影响
        except Exception as e:
            warning = f"评论已采集但落库失败: {e}"
            logger.exception(warning)
            if session is not None:
                session.rollback()
            self.last_save_result = {'success': False, 'saved_count': 0, 'warning': warning}
            return self.last_save_result
        # 异常处理
        finally:
            # 关闭连接释放资源
            # 释放连接/窗口资源
            if session is not None:
                session.close()
