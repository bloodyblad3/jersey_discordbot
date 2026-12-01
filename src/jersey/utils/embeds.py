import nextcord

def create_embed(
    title: str, 
    description: str = None, 
    guild: nextcord.Guild = None, 
    color: int = 0xB30000, 
    url: str = None
) -> nextcord.Embed:
    """Создает базовый эмбед в стиле сервера."""
    embed = nextcord.Embed(title=title, description=description, color=color, url=url)
    
    # Если передан сервер и у него есть иконка — добавляем в футер
    icon_url = guild.icon.url if guild and guild.icon else None
    embed.set_footer(text="Jersey • News & Roles", icon_url=icon_url)
    
    return embed