pip install discord

import discord
from discord import app_commands
from discord.ext import commands

intents = discord.Intents.default()

bot = commands.Bot(
    command_prefix="!",
    intents=intents
)


@bot.event
async def on_ready():
    print(f"Downloady iniciado como {bot.user}")

    try:
        comandos = await bot.tree.sync()
        print(f"{len(comandos)} comando(s) sincronizado(s).")
    except Exception as erro:
        print(f"Erro ao sincronizar comandos: {erro}")


@bot.tree.command(
    name="publicar",
    description="Publica um arquivo no canal de downloads."
)
@app_commands.describe(
    nome="Nome do arquivo ou conteúdo",
    descricao="Descrição do que será publicado",
    link="Link para baixar o arquivo",
    arquivo="Nome do arquivo para download"
)
async def publicar(
    interaction: discord.Interaction,
    nome: str,
    descricao: str,
    link: str,
    arquivo: str
):
    embed = discord.Embed(
        title=nome,
        description=descricao,
        color=discord.Color.blue()
    )

    embed.add_field(
        name="Arquivo",
        value=arquivo,
        inline=False
    )

    embed.add_field(
        name="Download",
        value=f"[Clique aqui para baixar]({link})",
        inline=False
    )

    embed.set_footer(
        text=f"Publicado por {interaction.user.display_name}"
    )

    await interaction.response.send_message(
        embed=embed,
        ephemeral=True
    )


print("Downloady preparado. Aguardando conexão com o Discord.")
